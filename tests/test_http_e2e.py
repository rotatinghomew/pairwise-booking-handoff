"""回环 HTTP 端到端：真实端口走授权码往返与认领/改签接口。"""
import json
import sys
import unittest
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import urlsplit, parse_qs
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly
from idv.web import (make_admin_handler, make_idp_handler,
                     make_migration_handler, make_rp_handler, serve)


def http(method, url, token=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


class HttpEndToEndTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.a = Assembly(self.root / "inputs",
                          ports={"idp": 0, "park-original": 0,
                                 "red-booking": 0, "red-mobile": 0,
                                 "blue-booking": 0, "migration": 0,
                                 "admin": 0},
                          admin_token="admin-token")
        self.servers = []
        self.threads = []
        self._start(make_idp_handler(self.a.idp), "idp")
        for client_id in ("park-original", "red-booking", "red-mobile",
                          "blue-booking"):
            self._start(make_rp_handler(self.a.rp(client_id)), client_id)
        self._start(make_migration_handler(self.a.migration), "migration")
        self._start(make_admin_handler(self.a.admin), "admin")
        self.urls = {name: f"http://127.0.0.1:{port}"
                     for name, port in self.a.ports.items()}

    def _start(self, handler, name):
        server = serve(handler, 0)
        self.a.ports[name] = server.server_port
        rp = self.a.rps.get(name)
        if rp is not None:
            rp.rebind_loopback(
                f"http://127.0.0.1:{server.server_port}")
        thread = Thread(target=server.serve_forever,
                        kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.servers.append(server)
        self.threads.append(thread)

    def tearDown(self):
        for server in self.servers:
            server.shutdown()
        for thread in self.threads:
            thread.join(timeout=3)
        for server in self.servers:
            server.server_close()

    def _login(self, client_id, login_id):
        _, started = http("POST", f"{self.urls[client_id]}/login",
                          body={"login_id": login_id})
        # 演练传输映射把 .invalid 回调换回了本机 RP 端口
        self.assertIn("127.0.0.1", started["redirect"])
        status, callback = http("GET", started["redirect"])
        self.assertEqual(status, 200)
        token = callback["session_token"]
        status, me = http("GET", f"{self.urls[client_id]}/me", token=token)
        self.assertEqual(status, 200)
        return token, me

    def test_full_claim_and_rebook_over_http(self):
        self.a.clock.set(11)
        status, offer = http("POST", f"{self.urls['migration']}/offers",
                             body={"booking": "b-245", "recipient": "red",
                                   "client_id": "red-booking"})
        self.assertEqual(status, 201)
        self.a.clock.set(12)
        token, me = self._login("red-booking", "owner-red")

        status, confirmed = http(
            "POST",
            f"{self.urls['migration']}/offers/{offer['offer_id']}/confirm",
            token=token, body={"client_id": "red-booking"})
        self.assertEqual(status, 200)
        self.assertEqual(confirmed["status"], "confirmed")

        # 运营方作用范围视图
        status, view = http("POST", f"{self.urls['migration']}/operator/view",
                            token=token, body={"client_id": "red-booking"})
        self.assertEqual(status, 200)
        self.assertEqual(view[0]["booking"], "b-245")
        self.assertTrue(view[0]["mine"])

        # 通过当前办理方改签
        status, _ = http(
            "POST",
            f"{self.urls['migration']}/bookings/b-245/rebook/begin",
            token=token, body={"client_id": "red-booking"})
        self.assertEqual(status, 200)
        status, done = http(
            "POST",
            f"{self.urls['migration']}/bookings/b-245/rebook/complete",
            token=token,
            body={"client_id": "red-booking",
                  "new_time": "2026-12-20T09:00:00Z"})
        self.assertEqual(status, 200)
        # 认领时台账为 rev8（edit 在 t=18 才生效），新运营方改签落 rev9
        self.assertEqual(done["revision"], 9)
        self.assertEqual(done["time"], "2026-12-20T09:00:00Z")

        # 管理员审计
        status, report = http(
            "GET", f"{self.urls['admin']}/audit/b-245",
            token="admin-token")
        self.assertEqual(status, 200)
        self.assertIn("handler_transfer",
                      [e["kind"] for e in report["trail"]])
        status, denied = http(
            "GET", f"{self.urls['admin']}/audit/b-245", token=token)
        self.assertEqual(status, 401)

    def test_booking_payload_omits_owner_and_legacy_view_is_read_only(self):
        self.a.clock.set(11)
        _, offer = http("POST", f"{self.urls['migration']}/offers",
                        body={"booking": "b-245", "recipient": "red",
                              "client_id": "red-booking"})
        self.a.clock.set(12)
        red_token, _ = self._login("red-booking", "owner-red")
        http("POST",
             f"{self.urls['migration']}/offers/{offer['offer_id']}/confirm",
             token=red_token, body={"client_id": "red-booking"})
        # 无会话不能读取预约详情
        status, _ = http(
            "GET", f"{self.urls['migration']}/bookings/b-245")
        self.assertEqual(status, 401)
        # 运营端能取到的预约材料不含内部人员编号
        status, booking = http(
            "GET",
            f"{self.urls['migration']}/bookings/b-245?client_id=red-booking",
            token=red_token)
        self.assertEqual(status, 200)
        self.assertNotIn("owner", booking)
        self.assertNotIn("person-126", str(booking))
        # blue 会话不能读 red 作用范围的预约
        self.a.clock.set(15)
        blue_token, _ = self._login("blue-booking", "owner-blue")
        status, _ = http(
            "GET",
            f"{self.urls['migration']}/bookings/b-245?client_id=blue-booking",
            token=blue_token)
        self.assertEqual(status, 403)
        # 旧端只读视图标明现行办理去向且不开放改签
        self.a.clock.set(4)
        park_token, _ = self._login("park-original", "owner-old")
        status, legacy = http(
            "POST", f"{self.urls['migration']}/bookings/b-245/legacy",
            token=park_token, body={"client_id": "park-original"})
        self.assertEqual(status, 200)
        self.assertFalse(legacy["rebook_open_here"])
        self.assertEqual(legacy["current_operator"], "red")
        status, _ = http(
            "POST",
            f"{self.urls['migration']}/bookings/b-245/rebook/begin",
            token=park_token, body={"client_id": "park-original"})
        self.assertEqual(status, 403)

    def test_code_replay_over_http_is_rejected(self):
        self.a.clock.set(12)
        _, started = http("POST", f"{self.urls['red-booking']}/login",
                          body={"login_id": "owner-red"})
        status, first = http("GET", started["redirect"])
        self.assertEqual(status, 200)
        # 同一回调再放一次 = 授权码/state 重放
        status, again = http("GET", started["redirect"])
        self.assertEqual(status, 400)

    def test_stale_offer_flow_over_http(self):
        self.a.clock.set(11)
        _, offer = http("POST", f"{self.urls['migration']}/offers",
                        body={"booking": "b-245", "recipient": "red",
                              "client_id": "red-booking"})
        # 新端先完成本人登录（停用窗口之前的有效登记代次）
        self.a.clock.set(12)
        red_token, _ = self._login("red-booking", "owner-red")
        # 旧端改签（revision 8 -> 9）
        self.a.clock.set(4)
        park_token, _ = self._login("park-original", "owner-old")
        # 旧端在 t=17 开始改签，观测修订 rev9 于 t=18 自动生效
        self.a.clock.set(17)
        status, _ = http(
            "POST",
            f"{self.urls['migration']}/bookings/b-245/rebook/begin",
            token=park_token, body={"client_id": "park-original"})
        self.assertEqual(status, 200)
        # 新端确认时被告知 stale（18s 仍在 revision 3 有效期内）
        self.a.clock.set(18)
        status, err = http(
            "POST",
            f"{self.urls['migration']}/offers/{offer['offer_id']}/confirm",
            token=red_token, body={"client_id": "red-booking"})
        self.assertEqual(status, 409)
        self.assertTrue(err["restart"])
        # 刷新后按新版本确认
        status, refreshed = http(
            "POST",
            f"{self.urls['migration']}/offers/{offer['offer_id']}/refresh")
        self.assertEqual(status, 200)
        self.assertEqual(refreshed["revision_seen"], 9)
        status, _ = http(
            "POST",
            f"{self.urls['migration']}/offers/{offer['offer_id']}/confirm",
            token=red_token, body={"client_id": "red-booking"})
        self.assertEqual(status, 200)

    def test_jwks_published_and_issuer_metadata(self):
        status, meta = http(
            "GET", f"{self.urls['idp']}/.well-known/openid-configuration")
        self.assertEqual(status, 200)
        status, jwks = http("GET", f"{self.urls['idp']}/jwks")
        self.assertEqual(status, 200)
        self.assertEqual(jwks["keys"][0]["alg"], "RS256")


if __name__ == "__main__":
    unittest.main()
