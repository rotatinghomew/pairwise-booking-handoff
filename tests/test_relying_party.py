"""依赖方：同扇区共享身份域、会话隔离与 RP 侧校验。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly
from idv.identities import IdPError
from idv.registry import RegistryError


class RelyingPartyTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.a = Assembly(self.root / "inputs")
        self.clock = self.a.clock

    def test_two_clients_same_sector_see_same_subject(self):
        self.clock.set(12)
        # red-mobile 没有预置登录，补一条同客户端的本人登录事实
        self.a.idp.record_login("owner-red-mobile", "person-126", "顾客甲",
                                "red-mobile", at=12)
        red_sid = self.a.login_flow("red-booking", "owner-red")
        mobile_sid = self.a.login_flow("red-mobile", "owner-red-mobile")
        red_me = self.a.rp("red-booking").whoami(red_sid)
        mobile_me = self.a.rp("red-mobile").whoami(mobile_sid)
        self.assertEqual(red_me["sub"], mobile_me["sub"])
        self.assertEqual(red_me["sector"], "red-only")
        # 会话彼此独立
        self.assertNotEqual(red_sid, mobile_sid)
        with self.assertRaises(IdPError):
            self.a.rp("blue-booking").session(red_sid)

    def test_rp_rejects_foreign_state_and_replayed_callback(self):
        self.clock.set(12)
        rp = self.a.rp("red-booking")
        started = rp.start_login("owner-red")
        from urllib.parse import urlsplit, parse_qs
        query = parse_qs(urlsplit(started["redirect"]).query)
        sid, _ = rp.handle_callback(query["code"][0], query["state"][0])
        self.assertTrue(sid)
        # state 只能用一次（_states 已弹出）
        with self.assertRaises(IdPError):
            rp.handle_callback(query["code"][0], query["state"][0])
        with self.assertRaises(IdPError):
            rp.handle_callback(query["code"][0], "unknown-state")

    def test_old_rp_cannot_see_new_sector_identifier(self):
        self.clock.set(4)
        park_sid = self.a.login_flow("park-original", "owner-old")
        park_me = self.a.rp("park-original").whoami(park_sid)
        self.clock.set(12)
        red_sid = self.a.login_flow("red-booking", "owner-red")
        red_me = self.a.rp("red-booking").whoami(red_sid)
        self.assertNotEqual(park_me["sub"], red_me["sub"])
        self.assertEqual(park_me["sector"], "shared-park")
        # 旧端会话里没有任何新扇区标识
        self.assertNotIn(red_me["sub"], str(park_me))

    def test_registry_effective_timeline(self):
        reg = self.a.registry
        self.assertEqual(reg.effective("red-booking", 12)["revision"], 3)
        with self.assertRaises(RegistryError):
            reg.effective("red-booking", 20)  # 停用窗口
        restored = reg.effective("red-booking", 23)
        self.assertEqual(restored["revision"], 5)
        self.assertEqual(restored["callback"], "https://red.invalid/new-return")
        with self.assertRaises(RegistryError):
            reg.require_revision("red-booking", 3, 23)


if __name__ == "__main__":
    unittest.main()
