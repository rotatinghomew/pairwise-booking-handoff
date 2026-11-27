"""认领受理：去向确认、版本失效、改签独占、办理权流转与作用范围。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly
from idv.bookings import BookingError
from idv.migration import MigrationError


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.a = Assembly(self.root / "inputs")
        self.m = self.a.migration
        self.clock = self.a.clock

    def tearDown(self):
        # 每个用例独立的预约台账与时钟，避免修订代次相互污染
        del self.a

    def _red_session(self, login="owner-red", at=12):
        self.clock.set(at)
        return self.a.login_flow("red-booking", login)

    def test_happy_path_claim_transfers_handler(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        self.assertEqual(offer["status"], "asked")
        # 确认单不携带内部人员编号
        self.assertNotIn("person-126", str(offer))
        sid = self._red_session()
        self.clock.set(14)
        confirmed = self.m.confirm(offer["offer_id"],
                                   self.a.rp("red-booking").session(sid))
        self.assertEqual(confirmed["status"], "confirmed")
        booking = self.a.bookings.get("b-245")
        self.assertEqual(booking["current_operator"], "red")
        # 认领后旧端不能再改签，新运营方可以
        park_sid = self._park_session()
        with self.assertRaises(BookingError) as caught:
            self.m.begin_rebook("b-245",
                                self.a.rp("park-original").session(park_sid))
        self.assertEqual(caught.exception.code, "forbidden")
        self.m.begin_rebook("b-245", self.a.rp("red-booking").session(sid))
        self.m.complete_rebook("b-245", self.a.rp("red-booking").session(sid),
                               "2026-12-12T08:00:00Z")
        # 认领时台账为 rev8（edit 在 t=18 才生效），新运营方改签落 rev9
        self.assertEqual(self.a.bookings.get("b-245")["revision"], 9)

    def _park_session(self, at=4):
        self.clock.set(at)
        return self.a.login_flow("park-original", "owner-old")

    def test_wrong_person_same_display_is_rejected(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        # other-red 是另一个内部主体 person-305，但 display 同为“顾客甲”
        sid = self.a.login_flow("red-booking", "other-red")
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid))
        self.assertEqual(caught.exception.code, "forbidden")
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "park")

    def test_cross_operator_confirm_is_rejected(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        self.clock.set(15)
        blue_sid = self.a.login_flow("blue-booking", "owner-blue")
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("blue-booking").session(blue_sid))
        self.assertEqual(caught.exception.code, "forbidden")

    def test_rebook_in_progress_blocks_transfer(self):
        self.clock.set(10)
        park_sid = self._park_session()
        self.m.begin_rebook("b-245",
                            self.a.rp("park-original").session(park_sid))
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        sid = self._red_session()
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid))
        self.assertEqual(caught.exception.code, "conflict")

    def test_completed_rebook_makes_offer_stale_not_silently_overwritten(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        # t=11 时确认依据是 rev8（before），用户已看到该版本
        self.assertEqual(offer["revision_seen"], 8)
        park_sid = self._park_session()
        # 旧端在 t=17 发起改签；观测到的 edit 修订在 t=18 生效（rev8 -> rev9）
        self.clock.set(17)
        self.m.begin_rebook("b-245",
                            self.a.rp("park-original").session(park_sid))
        self.clock.set(18)
        self.assertEqual(self.a.bookings.get("b-245")["revision"], 9)
        sid = self._red_session()
        self.clock.set(18)
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid))
        self.assertEqual(caught.exception.code, "stale_offer")
        stale = self.m.get_offer(offer["offer_id"])
        self.assertEqual(stale.status, "stale")
        self.assertTrue(stale.stale_reasons)
        # 旧端改签事实保留，未被覆盖
        self.assertEqual(self.a.bookings.get("b-245")["revision"], 9)
        # 用户确认新版本后重新认领
        refreshed = self.m.refresh_offer(offer["offer_id"])
        self.assertEqual(refreshed["revision_seen"], 9)
        self.assertEqual(refreshed["status"], "asked")
        self.m.confirm(offer["offer_id"],
                       self.a.rp("red-booking").session(sid))
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "red")

    def test_disabled_callback_restarts_inflight_offer(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        sid = self._red_session()
        self.clock.set(20)  # 回调被停用（19s 生效）
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid))
        self.assertTrue(caught.exception.restart)
        self.assertEqual(self.m.get_offer(offer["offer_id"]).status, "stale")

    def test_restored_registration_requires_new_login_and_refresh(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        sid_old = self._red_session()  # 停用前（12s）已完成的本人登录
        # 停用窗口里在途认领必须先按新边界重来
        self.clock.set(20)
        with self.assertRaises(MigrationError):
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid_old))
        self.clock.set(23)  # 新登记 revision 5 + 新回调
        # 先刷新确认单到新代次
        refreshed = self.m.refresh_offer(offer["offer_id"])
        self.assertEqual(refreshed["relying_revision"], 5)
        # 用恢复后的登录（新回调）完成新登录
        sid = self.a.login_flow("red-booking", "owner-red-restored")
        self.m.confirm(offer["offer_id"],
                       self.a.rp("red-booking").session(sid))
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "red")

    def test_claimed_booking_is_not_sent_back(self):
        offer = self.m.create_offer("b-245", "red", "red-booking")
        sid = self._red_session()
        self.m.confirm(offer["offer_id"],
                       self.a.rp("red-booking").session(sid))
        # 后续登记代次再变化，也不影响已认领预约的办理权
        self.clock.set(20)
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "red")
        self.clock.set(23)
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "red")

    def test_single_current_rebook_entry(self):
        park_sid = self._park_session()
        self.m.begin_rebook("b-245",
                            self.a.rp("park-original").session(park_sid))
        with self.assertRaises(BookingError):
            self.m.begin_rebook("b-245",
                                self.a.rp("park-original").session(park_sid))
        # 客服通过没有当前办理权的一侧改签也被拒
        red_sid = self._red_session()
        with self.assertRaises(BookingError):
            self.m.begin_rebook("b-245",
                                self.a.rp("red-booking").session(red_sid))

    def test_two_operators_each_handle_own_booking_independently(self):
        # red 的 b-245 与 blue 的 b-989 互不影响，各次认领不给对家控制权
        self.clock.set(11)
        red_offer = self.m.create_offer("b-245", "red", "red-booking")
        red_sid = self._red_session()
        self.m.confirm(red_offer["offer_id"],
                       self.a.rp("red-booking").session(red_sid))
        self.clock.set(20)
        blue_offer = self.m.create_offer("b-989", "blue", "blue-booking")
        blue_sid = self.a.login_flow("blue-booking", "owner-blue")
        self.m.confirm(blue_offer["offer_id"],
                       self.a.rp("blue-booking").session(blue_sid))
        self.assertEqual(self.a.bookings.get("b-245")["current_operator"], "red")
        self.assertEqual(self.a.bookings.get("b-989")["current_operator"], "blue")
        # red 不能改签 blue 的预约
        with self.assertRaises(BookingError):
            self.m.begin_rebook("b-989",
                                self.a.rp("red-booking").session(red_sid))

    def test_operator_scope_view_is_limited(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        red_sid = self._red_session()
        self.m.confirm(offer["offer_id"],
                       self.a.rp("red-booking").session(red_sid))
        red_view = self.m.operator_view(
            self.a.rp("red-booking").session(red_sid))
        self.assertEqual({row["booking"] for row in red_view}, {"b-245"})
        blue_sid = self.a.login_flow("blue-booking", "owner-blue")
        blue_view = self.m.operator_view(
            self.a.rp("blue-booking").session(blue_sid))
        self.assertEqual({row["booking"] for row in blue_view}, {"b-989"})
        # 运营端视图没有任何主体编号
        self.assertNotIn("person", str(red_view))

    def test_offer_for_wrong_operator_is_refused(self):
        self.clock.set(11)
        with self.assertRaises(MigrationError):
            self.m.create_offer("b-245", "blue", "blue-booking")

    def test_pending_lookup_shows_where_to_go_midway(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        pending = self.m.pending_for_booking("b-245")
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["recipient"], "red")
        self.assertEqual(pending[0]["status"], "asked")

    def test_sector_change_restarts_inflight_offer(self):
        self.clock.set(11)
        offer = self.m.create_offer("b-245", "red", "red-booking")
        sid = self._red_session()
        # 管理员调整 red-booking 的扇区并启用新代次
        self.a.registry._rows.append({
            "key": "red-resector", "operator": "red",
            "client": "red-booking", "sector": "red-resected",
            "callback": "https://red.invalid/return",
            "revision": 6, "at": 21,
        })
        self.clock.set(21)
        with self.assertRaises(MigrationError) as caught:
            self.m.confirm(offer["offer_id"],
                           self.a.rp("red-booking").session(sid))
        self.assertTrue(caught.exception.restart)
        self.assertEqual(self.m.get_offer(offer["offer_id"]).status, "stale")
        # 刷新按新扇区重建确认依据
        refreshed = self.m.refresh_offer(offer["offer_id"])
        self.assertEqual(refreshed["relying_revision"], 6)


if __name__ == "__main__":
    unittest.main()
