"""预约认领与办理权流转受理服务。

认领不是“把两侧主体编号互发核对”，而是由身份端在内部解释成对主体，
受理服务只在 *指定去向内部* 核对同一人、同一设备、同一订单。

状态机（每个去向确认单 offer）：

- ``asked``     用户已指定运营方去向，等待在该运营方完成本人新登录后确认
- ``stale``     确认依据发生变化（预约被改签、扇区/回调信任边界变更），
                必须按当前有效版本重新确认，不会默默覆盖旧端改签
- ``confirmed`` 认领完成，办理权已转到该运营方
"""
import secrets

from .identities import IdPError
from .registry import RegistryError


class MigrationError(Exception):
    def __init__(self, code, message, restart=False):
        super().__init__(message)
        self.code = code
        self.message = message
        # restart=True 表示信任边界已变，在途认领必须从头开始
        self.restart = restart


class Offer:
    def __init__(self, offer_id, booking_id, recipient, client_id,
                 revision_seen, relying_revision, sector, sub, at):
        self.offer_id = offer_id
        self.booking_id = booking_id
        self.recipient = recipient
        self.client_id = client_id
        self.revision_seen = revision_seen
        self.relying_revision = relying_revision
        self.sector = sector
        self.sub = sub
        self.status = "asked"
        self.created_at = at
        self.updated_at = at
        self.stale_reasons = []
        self.confirmations = []

    def public_view(self):
        return {
            "offer_id": self.offer_id,
            "booking": self.booking_id,
            "recipient": self.recipient,
            "client_id": self.client_id,
            "status": self.status,
            "revision_seen": self.revision_seen,
            "relying_revision": self.relying_revision,
            "stale_reasons": list(self.stale_reasons),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class MigrationService:
    def __init__(self, bookings, idp, registry, rps, clock):
        self.bookings = bookings
        self.idp = idp
        self.registry = registry
        self.rps = rps                      # client_id -> RelyingParty
        self.clock = clock
        self._offers = {}                   # offer_id -> Offer
        self._audit = []

    # -- 管理端/用户入口：创建去向确认单 -----------------------------------
    def create_offer(self, booking_id, recipient, client_id):
        """用户按具体运营方确认去向（不代表自动认领，仍需对方侧新登录）。"""
        at = self.clock.now()
        booking = self.bookings.get(booking_id)
        entry = self.registry.effective(client_id, at)
        if entry["operator"] != recipient:
            raise MigrationError("forbidden", "客户端的运营归属与所选去向不一致")
        if booking["operator"] != recipient:
            raise MigrationError(
                "forbidden", "该预约的接续归属不是这家运营方，不能向其分流")
        if client_id not in self.rps:
            raise MigrationError("forbidden", "该客户端不属于本次登记的依赖方")
        offer_id = "offer-" + secrets.token_hex(6)
        # 确认单只记录该去向扇区下的成对主体，内部人员编号不出现在运营端视图。
        sector = entry["sector"]
        sub = self.idp.subject_for(booking["owner"], sector)
        offer = Offer(offer_id, booking_id, recipient, client_id,
                      booking["revision"], entry["revision"], sector, sub, at)
        self._offers[offer_id] = offer
        self._audit.append({
            "at": at, "booking": booking_id, "kind": "offer_created",
            "operator": recipient, "client_id": client_id,
            "revision_seen": offer.revision_seen,
            "relying_revision": entry["revision"],
        })
        return offer.public_view()

    def get_offer(self, offer_id):
        offer = self._offers.get(offer_id)
        if offer is None:
            raise MigrationError("not_found", "认领确认单不存在")
        self._refresh_status(offer)
        return offer

    def pending_for_booking(self, booking_id):
        """办到一半时查询当前应去哪家：返回该预约全部确认单的现状。"""
        return [self._refresh_status(o).public_view()
                for o in self._offers.values() if o.booking_id == booking_id]

    # -- 运营方侧：带本侧登录会话完成确认 -----------------------------------
    def confirm(self, offer_id, session):
        """在去向运营方完成本人新登录后，确认认领同一人/设备/订单。"""
        at = self.clock.now()
        offer = self.get_offer(offer_id)
        session_client = session["client_id"]

        # 1) 只能在该去向内部认领，别家会话碰不到这张确认单。
        if session_client != offer.client_id:
            raise MigrationError(
                "forbidden", "登录客户端与认领去向不一致，禁止跨运营方认领")
        rp = self.rps.get(session_client)
        if rp is None or rp.operator != offer.recipient:
            raise MigrationError("forbidden", "本侧没有该预约的认领作用范围")

        # 2) 信任边界复核：扇区调整、回调停用、登记代次变化都要重来。
        try:
            entry = self.registry.effective(offer.client_id, at)
            self.registry.require_revision(
                offer.client_id, offer.relying_revision, at)
        except RegistryError as exc:
            self._mark_stale(offer, f"信任边界变更：{exc}")
            raise MigrationError("restart_required",
                                 "依赖方登记已变化，未办理完的认领须重新开始",
                                 restart=True) from exc
        if entry["sector"] != offer.sector:
            self._mark_stale(offer, f"扇区已由 {offer.sector} 调整为 {entry['sector']}")
            raise MigrationError("restart_required",
                                 "扇区设置已改变，须按新信任边界重新登录",
                                 restart=True)

        # 3) 主体必须由身份端在本扇区内解释，绝不接受跨扇区/别家编号。
        try:
            internal = self.idp.resolve_subject(session["sub"], offer.sector)
        except IdPError as exc:
            raise MigrationError("forbidden",
                                 "无法在本扇区内解释该主体，拒绝认领") from exc

        # 4) 预约现状复核：同一人、同一设备、同一订单。
        booking = self.bookings.get(offer.booking_id)
        self._refresh_status(offer)
        if offer.status == "stale":
            raise MigrationError(
                "stale_offer",
                "确认依据已变化，请先按当前有效版本重新确认", restart=True)
        if internal != booking["owner"]:
            raise MigrationError("forbidden", "登录的本人与预约归属人不一致")
        if offer.revision_seen != booking["revision"]:
            self._mark_stale(offer,
                             f"预约已由修订 {offer.revision_seen} 更新为 {booking['revision']}")
            raise MigrationError("stale_offer",
                                 "预约时段/设备已变化，不能按旧版本认领", restart=True)
        if offer.booking_id != booking["booking"]:
            raise MigrationError("forbidden", "确认单与预约订单不一致")

        # 5) 旧端正在改签时不能转移；已完成的改签使确认单变 stale 而不是被覆盖。
        if booking["rebooking"]:
            raise MigrationError(
                "conflict", "旧端正在改签，请等改签结束后按新版本重新确认")

        # 6) 完成认领：办理权流转，单次认领不赋予任何其他侧控制权。
        self.bookings.transfer_handler(booking["booking"], offer.recipient, at)
        offer.status = "confirmed"
        offer.updated_at = at
        offer.confirmations.append({
            "at": at, "client_id": session_client,
            "login_id": session["login_id"], "revision": booking["revision"],
        })
        self._audit.append({
            "at": at, "booking": booking["booking"], "kind": "claim_confirmed",
            "operator": offer.recipient, "client_id": session_client,
            "revision": booking["revision"],
        })
        return offer.public_view()

    def refresh_offer(self, offer_id):
        """用户确认实际有效的新版本：用当前登记与当前预约重建确认依据。"""
        at = self.clock.now()
        offer = self.get_offer(offer_id)
        if offer.status == "confirmed":
            raise MigrationError("forbidden", "认领已完成，无需刷新")
        booking = self.bookings.get(offer.booking_id)
        entry = self.registry.effective(offer.client_id, at)
        offer.revision_seen = booking["revision"]
        offer.relying_revision = entry["revision"]
        offer.sector = entry["sector"]
        offer.sub = self.idp.subject_for(booking["owner"], entry["sector"])
        offer.status = "asked"
        offer.updated_at = at
        offer.stale_reasons = []
        self._audit.append({
            "at": at, "booking": offer.booking_id, "kind": "offer_refreshed",
            "operator": offer.recipient, "client_id": offer.client_id,
            "revision_seen": booking["revision"],
            "relying_revision": entry["revision"],
        })
        return offer.public_view()

    # -- 改签受理：只有当前办理方可以 --------------------------------------
    def begin_rebook(self, booking_id, session):
        rp = self._rp_of_session(session)
        return self.bookings.begin_rebook(booking_id, rp.operator, self.clock.now())

    def complete_rebook(self, booking_id, session, new_time, new_resource=None):
        rp = self._rp_of_session(session)
        return self.bookings.complete_rebook(
            booking_id, rp.operator, new_time, new_resource, self.clock.now())

    def _rp_of_session(self, session):
        rp = self.rps.get(session["client_id"])
        if rp is None:
            raise MigrationError("forbidden", "未知依赖方会话")
        return rp

    def legacy_view(self, booking_id, session):
        """旧端（park）认领后仍可只读查看本人预约的历史与现行办理去向。

        只读：不返回任何可改签凭据，办理权已不在旧端时显式标明应去的一侧。
        """
        rp = self._rp_of_session(session)
        if rp.operator != "park":
            raise MigrationError("forbidden", "旧端视图仅向原平台依赖方开放")
        booking = self.bookings.get(booking_id)
        return {
            "booking": booking["booking"],
            "resource": booking["resource"],
            "time": booking["time"],
            "revision": booking["revision"],
            "current_operator": booking["current_operator"],
            "rebook_open_here": booking["current_operator"] == "park",
            "history": self.audit_trail(booking_id),
        }

    # -- 运营方作用范围自查 -------------------------------------------------
    def operator_view(self, session):
        """未获该作用范围的运营方只能看到自己一侧的情况。"""
        rp = self._rp_of_session(session)
        result = []
        for booking in self.bookings.list_for_operator(rp.operator):
            result.append({
                "booking": booking["booking"],
                "resource": booking["resource"],
                "time": booking["time"],
                "revision": booking["revision"],
                "current_operator": booking["current_operator"],
                "mine": booking["current_operator"] == rp.operator,
            })
        return result

    def audit_trail(self, booking_id):
        """园区管理员核对一份预约的办理权流转（不含任何主体编号）。"""
        self.bookings.get(booking_id)  # 存在性校验
        events = [dict(e) for e in self.bookings.events(booking_id)]
        events.extend(e for e in self._audit if e["booking"] == booking_id)
        for event in events:
            event.pop("sub", None)
            event.pop("subject", None)
            event.pop("owner", None)
        events.sort(key=lambda e: (e["at"], e["kind"]))
        return events

    # -- 内部 ----------------------------------------------------------------
    def _refresh_status(self, offer):
        """按当前预约与登记重算确认单是否仍可执行。"""
        if offer.status == "confirmed":
            return offer
        booking = self.bookings.get(offer.booking_id)
        if booking["revision"] != offer.revision_seen:
            self._mark_stale(
                offer,
                f"预约已由修订 {offer.revision_seen} 更新为 {booking['revision']}")
            return offer
        try:
            entry = self.registry.effective(offer.client_id, self.clock.now())
        except RegistryError as exc:
            self._mark_stale(offer, f"回调/登记停用：{exc}")
            return offer
        if entry["revision"] != offer.relying_revision:
            self._mark_stale(offer,
                             f"依赖方登记代次已变为 {entry['revision']}，须重新登录")
            return offer
        if entry["sector"] != offer.sector:
            self._mark_stale(offer, f"扇区已调整为 {entry['sector']}")
            return offer
        # 依据与现状一致：若此前因同一版本问题置 stale，保持 stale 等待显式刷新，
        # 但 asked 状态不会被错误翻转。
        return offer

    def _mark_stale(self, offer, reason):
        changed = offer.status != "stale"
        offer.status = "stale"
        offer.updated_at = self.clock.now()
        if reason not in offer.stale_reasons:
            offer.stale_reasons.append(reason)
        # 同一原因只审计一次，避免重复查询刷出大量重复事件
        if not any(e["booking"] == offer.booking_id
                   and e.get("reason") == reason
                   for e in self._audit):
            self._audit.append({
                "at": self.clock.now(), "booking": offer.booking_id,
                "kind": "offer_stale", "operator": offer.recipient,
                "client_id": offer.client_id, "reason": reason,
            })
