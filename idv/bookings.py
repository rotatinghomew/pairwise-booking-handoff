"""预约台账。

每个预约登记号全站唯一，保存修订代次（revision）、时段与资源号；
同一预约在任意时刻只有 *一个当前办理方*（current_operator），改签历史
全程留痕。旧端在认领完成后仍保留本人的操作记录，但不再有改签受理权。
"""
import threading


class BookingError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class BookingStore:
    def __init__(self, rows):
        self._lock = threading.RLock()
        self._bookings = {}
        self._events = []
        self._pending_revisions = []
        # 同一预约的多条观测按更新时间排序：最早一条建立台账，后续修订
        # 是在各自 updated_at 时刻才生效的外部改签事实，由 apply_due_revisions
        # 随虚拟时钟重放——这样 t=11 的认领看到的仍是 rev8，t=18 后才是 rev9。
        ordered = sorted(rows.values(), key=lambda row: (row["updated_at"],
                                                         row["revision"]))
        for row in ordered:
            existing = self._bookings.get(row["booking"])
            if existing is None:
                self._bookings[row["booking"]] = {
                    "booking": row["booking"],
                    "owner": row["owner"],        # 内部人员编号，仅服务端可见
                    "operator": row["operator"],  # 预约归属运营方
                    "resource": row["resource"],
                    "time": row["time"],
                    "revision": row["revision"],
                    "updated_at": row["updated_at"],
                    "current_operator": "park",   # 拆分前办理入口在旧端
                    "rebooking": False,
                }
                self._events.append({
                    "at": row["updated_at"], "booking": row["booking"],
                    "kind": "registered", "operator": row["operator"],
                    "revision": row["revision"],
                })
            else:
                self._pending_revisions.append(dict(row))

    def apply_due_revisions(self, at):
        """把到达生效时间的观测修订重放进台账（模拟旧端已完成的改签）。"""
        with self._lock:
            remaining = []
            for row in self._pending_revisions:
                if row["updated_at"] > at:
                    remaining.append(row)
                    continue
                booking = self._require(row["booking"])
                if row["revision"] <= booking["revision"]:
                    continue  # 已被更新的本地改签覆盖，观测修订直接归档
                was_rebooking = booking["rebooking"]
                booking["resource"] = row["resource"]
                booking["time"] = row["time"]
                booking["revision"] = row["revision"]
                booking["updated_at"] = row["updated_at"]
                # 外部观测到的新修订意味着旧端改签已经落定
                booking["rebooking"] = False
                self._events.append({
                    "at": row["updated_at"], "booking": row["booking"],
                    "kind": "rebook_complete" if was_rebooking
                    else "observed_revision",
                    "operator": row["operator"],
                    "revision": row["revision"],
                    "time": row["time"], "resource": row["resource"],
                })
            self._pending_revisions = remaining

    def get(self, booking_id):
        with self._lock:
            self.apply_due_revisions(self._now())
            booking = self._bookings.get(booking_id)
            if booking is None:
                raise BookingError("not_found", f"预约 {booking_id} 不存在")
            return dict(booking)

    def _now(self):
        # 时钟由装配层注入为实例属性；缺省视为 0，保持单元可用性
        return getattr(self, "_clock_now", lambda: 0)()

    def list_for_operator(self, operator):
        with self._lock:
            self.apply_due_revisions(self._now())
            return [dict(b) for b in self._bookings.values()
                    if b["operator"] == operator]

    def begin_rebook(self, booking_id, operator, at):
        """占用唯一的当前改签入口。"""
        with self._lock:
            booking = self._require(booking_id)
            if booking["current_operator"] != operator:
                raise BookingError(
                    "forbidden",
                    "只有拥有当前办理权的一侧能改签，本侧没有该预约的办理权")
            if booking["rebooking"]:
                raise BookingError("conflict", "该预约已有正在进行的改签")
            booking["rebooking"] = True
            self._events.append({
                "at": at, "booking": booking_id, "kind": "rebook_begin",
                "operator": operator, "revision": booking["revision"],
            })
            return dict(booking)

    def complete_rebook(self, booking_id, operator, new_time, new_resource, at):
        """完成改签：修订代次递增，时段/资源更新，留下不可覆盖的事实。"""
        with self._lock:
            booking = self._require(booking_id)
            if booking["current_operator"] != operator:
                raise BookingError("forbidden", "办理权已转移，不能继续本次改签")
            if not booking["rebooking"]:
                raise BookingError("conflict", "该预约没有进行中的改签")
            booking["rebooking"] = False
            booking["revision"] += 1
            booking["time"] = new_time
            if new_resource is not None:
                booking["resource"] = new_resource
            booking["updated_at"] = at
            self._events.append({
                "at": at, "booking": booking_id, "kind": "rebook_complete",
                "operator": operator, "revision": booking["revision"],
                "time": new_time, "resource": booking["resource"],
            })
            return dict(booking)

    def cancel_rebook(self, booking_id, at):
        with self._lock:
            booking = self._require(booking_id)
            booking["rebooking"] = False
            self._events.append({
                "at": at, "booking": booking_id, "kind": "rebook_cancel",
                "operator": booking["current_operator"],
                "revision": booking["revision"],
            })

    def transfer_handler(self, booking_id, new_operator, at):
        """认领完成后转移当前办理权（只能单向流转到归属运营方）。"""
        with self._lock:
            booking = self._require(booking_id)
            old = booking["current_operator"]
            if old == new_operator:
                return dict(booking)
            if booking["rebooking"]:
                raise BookingError("conflict", "旧端改签尚未结束，不能转移办理权")
            booking["current_operator"] = new_operator
            self._events.append({
                "at": at, "booking": booking_id, "kind": "handler_transfer",
                "from_operator": old, "operator": new_operator,
                "revision": booking["revision"],
            })
            return dict(booking)

    def events(self, booking_id=None):
        with self._lock:
            return [dict(e) for e in self._events
                    if booking_id is None or e["booking"] == booking_id]

    def _require(self, booking_id):
        booking = self._bookings.get(booking_id)
        if booking is None:
            raise BookingError("not_found", f"预约 {booking_id} 不存在")
        return booking
