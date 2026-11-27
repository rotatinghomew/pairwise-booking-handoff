"""身份端：成对主体、授权码一次性与客户端绑定、RS256 令牌校验。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly
from idv.crypto import SigningError
from idv.identities import IdPError
from idv.registry import RegistryError


class IdentityTest(unittest.TestCase):
    def setUp(self):
        self.a = Assembly(Path(__file__).resolve().parents[1] / "inputs")
        self.idp, self.registry, self.clock = self.a.idp, self.a.registry, self.a.clock

    def test_same_sector_shares_subject_cross_sector_differs(self):
        # 同一扇区 red-only 的两个客户端对同一个人拿到相同成对主体
        self.clock.set(12)
        red = self.idp.subject_for("person-126", "red-only")
        mobile = self.idp.subject_for("person-126", "red-only")
        blue = self.idp.subject_for("person-126", "blue-only")
        park = self.idp.subject_for("person-126", "shared-park")
        self.assertEqual(red, mobile)
        self.assertEqual(len({red, blue, park}), 3)
        # 不透明：成对主体里不出现内部编号
        self.assertNotIn("126", red)

    def test_login_is_bound_to_its_client(self):
        self.clock.set(12)
        # owner-red 是 red-booking 的登录，不能拿去给 blue 或旧端换身份
        with self.assertRaises(IdPError) as caught:
            self.idp.authorize("owner-red", "blue-booking",
                               "https://blue.invalid/return", "s", "n")
        self.assertEqual(caught.exception.code, "access_denied")
        with self.assertRaises(IdPError):
            self.idp.authorize("owner-red", "park-original",
                               "https://park.invalid/return", "s", "n")

    def test_callback_must_match_registration(self):
        self.clock.set(12)
        with self.assertRaises(IdPError):
            self.idp.authorize("owner-red", "red-booking",
                               "https://evil.invalid/return", "s", "n")

    def test_authorization_code_single_use_and_client_bound(self):
        self.clock.set(12)
        grant = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s1", "n1")
        token = self.idp.exchange(
            grant["code"], "red-booking", "https://red.invalid/return")
        claims = self.idp.verify_id_token(
            token["id_token"], "red-booking", "n1")
        self.assertEqual(claims["aud"], "red-booking")
        # 已使用的授权码不能给另一次登录使用
        with self.assertRaises(IdPError) as again:
            self.idp.exchange(grant["code"], "red-booking",
                              "https://red.invalid/return")
        self.assertEqual(again.exception.code, "invalid_grant")
        # 换码客户端/回调不一致同样拒绝
        grant2 = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s2", "n2")
        with self.assertRaises(IdPError):
            self.idp.exchange(grant2["code"], "blue-booking",
                              "https://blue.invalid/return")
        with self.assertRaises(IdPError):
            self.idp.exchange(grant2["code"], "red-booking",
                              "https://red.invalid/wrong")

    def test_code_expires_inside_lifetime(self):
        self.clock.set(12)
        grant = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s", "n")
        self.clock.advance(46)  # code_lifetime_s = 45
        with self.assertRaises(IdPError):
            self.idp.exchange(grant["code"], "red-booking",
                              "https://red.invalid/return")

    def test_id_token_expiry_is_enforced(self):
        self.clock.set(12)
        grant = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s", "n1")
        token = self.idp.exchange(
            grant["code"], "red-booking", "https://red.invalid/return")
        self.idp.verify_id_token(token["id_token"], "red-booking", "n1")
        self.clock.advance(91)  # id_token_lifetime_s = 90
        with self.assertRaises(IdPError):
            self.idp.verify_id_token(token["id_token"], "red-booking", "n1")

    def test_id_token_signature_audience_nonce_enforced(self):
        self.clock.set(12)
        grant = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s", "n1")
        token = self.idp.exchange(
            grant["code"], "red-booking", "https://red.invalid/return")
        self.idp.verify_id_token(token["id_token"], "red-booking", "n1")
        with self.assertRaises(IdPError):  # nonce 不符
            self.idp.verify_id_token(token["id_token"], "red-booking", "other")
        with self.assertRaises(IdPError):  # 受众不符
            self.idp.verify_id_token(token["id_token"], "blue-booking", "n1")
        # 篡改签名立即失效
        head, body, sig = token["id_token"].split(".")
        tampered = head + "." + body + "." + sig[:-2] + ("aa" if sig[-2:] != "aa" else "bb")
        with self.assertRaises(SigningError):
            self.idp.verify_id_token(tampered, "red-booking", "n1")

    def test_internal_subject_never_in_token(self):
        self.clock.set(12)
        session_id = self.a.login_flow("red-booking", "owner-red")
        session = self.a.rp("red-booking").session(session_id)
        self.assertNotIn("person-126", session["id_token"])
        self.assertNotIn("person-126", str(session["claims"]))

    def test_resolve_subject_only_within_sector(self):
        sub_red = self.idp.subject_for("person-126", "red-only")
        self.assertEqual(self.idp.resolve_subject(sub_red, "red-only"),
                         "person-126")
        # 把 red 扇区的成对主体拿到 blue 扇区解释必须失败
        with self.assertRaises(IdPError):
            self.idp.resolve_subject(sub_red, "blue-only")

    def test_disabled_registration_blocks_authorize_and_exchange(self):
        self.clock.set(12)
        grant = self.idp.authorize(
            "owner-red", "red-booking", "https://red.invalid/return", "s", "n")
        self.clock.set(20)  # red-disabled 在 19s 停用
        with self.assertRaises(RegistryError):
            self.registry.effective("red-booking", 20)
        with self.assertRaises(IdPError):
            self.idp.exchange(grant["code"], "red-booking",
                              "https://red.invalid/return")
        with self.assertRaises(IdPError):
            self.idp.authorize("owner-red", "red-booking",
                               "https://red.invalid/return", "s2", "n2")
        # 恢复后登记的是新回调，旧回调不再被接受
        self.clock.set(23)
        with self.assertRaises(IdPError):
            self.idp.authorize("owner-red", "red-booking",
                               "https://red.invalid/return", "s3", "n3")
        ok = self.idp.authorize(
            "owner-red-restored", "red-booking",
            "https://red.invalid/new-return", "s4", "n4")
        token = self.idp.exchange(
            ok["code"], "red-booking", "https://red.invalid/new-return")
        self.assertEqual(
            self.idp.verify_id_token(token["id_token"], "red-booking", "n4")["aud"],
            "red-booking")


if __name__ == "__main__":
    unittest.main()
