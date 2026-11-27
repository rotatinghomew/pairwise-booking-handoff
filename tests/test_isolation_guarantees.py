"""跨扇区/跨主体泄露的专项负面测试。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly
from idv.identities import IdPError
from idv.migration import MigrationError


class IsolationTest(unittest.TestCase):
    def setUp(self):
        self.a = Assembly(Path(__file__).resolve().parents[1] / "inputs")
        self.clock = self.a.clock

    def test_pairwise_subjects_are_unlinkable_across_sectors(self):
        red = self.a.idp.subject_for("person-126", "red-only")
        blue = self.a.idp.subject_for("person-126", "blue-only")
        park = self.a.idp.subject_for("person-126", "shared-park")
        # 三个扇区三套互不相同的成对标识
        self.assertEqual(len({red, blue, park}), 3)
        # 不同的人在同一扇区也不能撞号
        other = self.a.idp.subject_for("person-305", "red-only")
        self.assertNotEqual(red, other)
        # red 拿自己的 sub 去 blue 扇区解释必须失败（无法跨扇区核对）
        with self.assertRaises(IdPError):
            self.a.idp.resolve_subject(red, "blue-only")
        with self.assertRaises(IdPError):
            self.a.idp.resolve_subject(blue, "red-only")

    def test_rp_payloads_never_carry_internal_or_foreign_subjects(self):
        self.clock.set(12)
        sid = self.a.login_flow("red-booking", "owner-red")
        me = self.a.rp("red-booking").whoami(sid)
        session = self.a.rp("red-booking").session(sid)
        blob = str(me) + session["id_token"] + str(session["claims"])
        self.assertNotIn("person-126", blob)
        self.assertNotIn("person-305", blob)
        # blue 的成对主体也不会出现在 red 的任何材料里
        blue_sub = self.a.idp.subject_for("person-126", "blue-only")
        self.assertNotIn(blue_sub, blob)

    def test_one_claim_cannot_grant_control_to_other_operator(self):
        self.clock.set(11)
        offer = self.a.migration.create_offer("b-245", "red", "red-booking")
        self.clock.set(12)
        red_sid = self.a.login_flow("red-booking", "owner-red")
        self.a.migration.confirm(
            offer["offer_id"], self.a.rp("red-booking").session(red_sid))
        # blue 对 b-245 没有任何作用范围：既不能建确认单也不能改签
        self.clock.set(15)
        blue_sid = self.a.login_flow("blue-booking", "owner-blue")
        with self.assertRaises(MigrationError):
            self.a.migration.create_offer("b-245", "blue", "blue-booking")
        from idv.bookings import BookingError
        with self.assertRaises(BookingError):
            self.a.migration.begin_rebook(
                "b-245", self.a.rp("blue-booking").session(blue_sid))
        # blue 视图里根本没有 b-245
        view = self.a.migration.operator_view(
            self.a.rp("blue-booking").session(blue_sid))
        self.assertNotIn("b-245", [row["booking"] for row in view])

    def test_old_rp_keeps_legacy_booking_access_after_claim(self):
        # 认领完成后旧端仍可只读查看本人已经发生的操作记录与现行去向
        self.clock.set(11)
        offer = self.a.migration.create_offer("b-245", "red", "red-booking")
        self.clock.set(12)
        red_sid = self.a.login_flow("red-booking", "owner-red")
        self.a.migration.confirm(
            offer["offer_id"], self.a.rp("red-booking").session(red_sid))
        park_sid = self.a.login_flow("park-original", "owner-old")
        legacy = self.a.migration.legacy_view(
            "b-245", self.a.rp("park-original").session(park_sid))
        self.assertFalse(legacy["rebook_open_here"])
        self.assertEqual(legacy["current_operator"], "red")
        self.assertTrue(legacy["history"])
        self.assertNotIn("owner", str(legacy))
        # 但旧端同时受理改签被拒
        from idv.bookings import BookingError
        with self.assertRaises(BookingError):
            self.a.migration.begin_rebook(
                "b-245", self.a.rp("park-original").session(park_sid))
        # 新运营方不能调用旧端视图
        with self.assertRaises(Exception):
            self.a.migration.legacy_view(
                "b-245", self.a.rp("red-booking").session(red_sid))

    def test_operator_facing_views_omit_internal_owner(self):
        self.clock.set(12)
        red_sid = self.a.login_flow("red-booking", "owner-red")
        view = self.a.migration.operator_view(
            self.a.rp("red-booking").session(red_sid))
        self.assertNotIn("owner", str(view))
        self.assertNotIn("person-126", str(view))


if __name__ == "__main__":
    unittest.main()
