"""管理员审计与“禁止全园区身份关联枚举”边界。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.admin import AdminError
from idv.app import Assembly


class AdminTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.a = Assembly(self.root / "inputs",
                          admin_token="admin-secret")
        self.clock = self.a.clock

    def test_audit_trail_follows_handler_transfer_without_subjects(self):
        self.clock.set(11)
        offer = self.a.migration.create_offer("b-245", "red", "red-booking")
        self.clock.set(12)
        sid = self.a.login_flow("red-booking", "owner-red")
        self.clock.set(14)
        self.a.migration.confirm(
            offer["offer_id"], self.a.rp("red-booking").session(sid))
        report = self.a.admin.booking_audit("admin-secret", "b-245")
        kinds = [e["kind"] for e in report["trail"]]
        self.assertIn("handler_transfer", kinds)
        self.assertEqual(report["current_operator"], "red")
        # 审计材料不含任何主体编号或成对主体
        flat = str(report)
        self.assertNotIn("person-126", flat)
        self.assertNotIn("pairwise-", flat)

    def test_admin_requires_token(self):
        with self.assertRaises(AdminError):
            self.a.admin.booking_audit("wrong-token", "b-245")

    def test_no_endpoint_enumerates_identity_linkage(self):
        # 管理员与受理服务公开方法清单中不存在“按主体列出关联”的能力
        admin_methods = {
            name for name in dir(self.a.admin) if not name.startswith("_")}
        self.assertEqual(
            admin_methods & {"subjects", "linkages", "identities",
                             "all_subjects", "list_identities"},
            set())
        migration_methods = {
            name for name in dir(self.a.migration) if not name.startswith("_")}
        self.assertEqual(
            migration_methods & {"subjects", "linkages", "identities",
                                 "all_subjects", "list_identities"},
            set())
        # 身份端的主体解释必须带具体 sub 且限扇区，不能枚举
        with self.assertRaises(TypeError):
            self.a.idp.resolve_subject()  # 缺参即不可调用，无全量入口

    def test_operator_cannot_read_admin_audit(self):
        # 运营方会话令牌不是管理员凭据
        self.clock.set(12)
        sid = self.a.login_flow("red-booking", "owner-red")
        with self.assertRaises(AdminError):
            self.a.admin.booking_audit(sid, "b-245")


if __name__ == "__main__":
    unittest.main()
