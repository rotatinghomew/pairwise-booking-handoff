"""回环 HTTP 传输层。

所有服务只监听 127.0.0.1。路由是装配层（:mod:`idv.app`）的薄封装，
安全判断全部在核心对象内完成，HTTP 层只负责 JSON 编解码与会话头传递。
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


def json_response(handler, status, value):
    payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.end_headers()
    handler.wfile.write(payload)


def read_json(handler):
    length = int(handler.headers.get("Content-Length") or 0)
    if not length:
        return {}
    return json.loads(handler.rfile.read(length).decode("utf-8"))


def error_status(exc):
    code = getattr(exc, "code", "")
    return {
        "invalid_request": 400,
        "invalid_grant": 400,
        "invalid_token": 401,
        "access_denied": 403,
        "unauthorized": 401,
        "forbidden": 403,
        "not_found": 404,
        "conflict": 409,
        "stale_offer": 409,
        "restart_required": 409,
    }.get(code, 400)


def error_body(exc):
    body = {"error": getattr(exc, "code", "error"),
            "message": str(exc)}
    if getattr(exc, "restart", False):
        body["restart"] = True
    return body


class _Base(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 演练保持安静
        pass

    def _send(self, status, value):
        json_response(self, status, value)

    def _exc(self, exc):
        self._send(error_status(exc), error_body(exc))

    def _bearer(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        return header[len("Bearer "):].strip() or None

    def _session(self, rp):
        token = self._bearer()
        if token is None:
            raise PermissionError("缺少 Bearer 会话令牌")
        return token, rp.session(token)


def make_idp_handler(idp):
    class Handler(_Base):
        def do_GET(self):
            path = urlsplit(self.path).path
            try:
                if path == "/.well-known/openid-configuration":
                    return self._send(200, {
                        "issuer": idp.issuer,
                        "authorization_endpoint": "/authorize",
                        "token_endpoint": "/token",
                        "jwks_uri": "/jwks",
                        "id_token_signing_alg_values_supported": ["RS256"],
                    })
                if path == "/jwks":
                    return self._send(200, idp.jwks())
                self._send(404, {"error": "not_found"})
            except Exception as exc:  # pragma: no cover
                self._exc(exc)

        def do_POST(self):
            path = urlsplit(self.path).path
            try:
                body = read_json(self)
                if path == "/authorize":
                    result = idp.authorize(
                        body["login_id"], body["client_id"],
                        body["redirect_uri"], body.get("state"),
                        body.get("nonce"))
                    return self._send(200, result)
                if path == "/token":
                    token = idp.exchange(
                        body["code"], body["client_id"], body["redirect_uri"])
                    return self._send(200, token)
                self._send(404, {"error": "not_found"})
            except Exception as exc:
                self._exc(exc)
    return Handler


def make_rp_handler(rp):
    class Handler(_Base):
        def do_GET(self):
            parts = urlsplit(self.path)
            try:
                if parts.path == "/callback":
                    query = parse_qs(parts.query)
                    session_id, _ = rp.handle_callback(
                        query["code"][0], query["state"][0])
                    return self._send(200, {"session_token": session_id})
                if parts.path == "/me":
                    token, _ = self._session(rp)
                    return self._send(200, rp.whoami(token))
                self._send(404, {"error": "not_found"})
            except PermissionError as exc:
                self._send(401, {"error": "unauthorized", "message": str(exc)})
            except Exception as exc:
                self._exc(exc)

        def do_POST(self):
            parts = urlsplit(self.path)
            try:
                if parts.path == "/login":
                    body = read_json(self)
                    return self._send(200, rp.start_login(body["login_id"]))
                if parts.path == "/logout":
                    token, _ = self._session(rp)
                    rp.logout(token)
                    return self._send(200, {"logged_out": True})
                self._send(404, {"error": "not_found"})
            except PermissionError as exc:
                self._send(401, {"error": "unauthorized", "message": str(exc)})
            except Exception as exc:
                self._exc(exc)
    return Handler


def make_migration_handler(migration):
    class Handler(_Base):
        def _authed_session(self, body):
            """从 Bearer 令牌 + client_id 解析某个 RP 的登录会话。"""
            token = self._bearer()
            client_id = body.get("client_id")
            rp = migration.rps.get(client_id) if token else None
            if rp is None:
                raise PermissionError("需要有效运营方会话与 client_id")
            return rp, rp.session(token)

        def do_GET(self):
            parts = urlsplit(self.path)
            try:
                if parts.path.startswith("/offers/"):
                    offer_id = parts.path[len("/offers/"):]
                    return self._send(200,
                                      migration.get_offer(offer_id).public_view())
                if parts.path.startswith("/bookings/") and \
                        parts.path.endswith("/offers"):
                    booking_id = parts.path[len("/bookings/"):-len("/offers")]
                    views = [o.public_view()
                             for o in migration.pending_for_booking(booking_id)]
                    return self._send(200, {"booking": booking_id, "offers": views})
                if parts.path.startswith("/bookings/"):
                    # 预约详情只对有登录会话的运营方开放，且仅限自己的作用范围
                    token = self._bearer()
                    if token is None:
                        return self._send(401, {"error": "unauthorized",
                                                "message": "需要运营方会话"})
                    client_id = parse_qs(parts.query).get("client_id", [None])[0]
                    rp = migration.rps.get(client_id)
                    if rp is None:
                        return self._send(403, {"error": "forbidden",
                                                "message": "未知客户端"})
                    rp.session(token)
                    booking_id = parts.path[len("/bookings/"):]
                    booking = migration.bookings.get(booking_id)
                    if booking["operator"] != rp.operator:
                        return self._send(403, {"error": "forbidden",
                                                "message": "不在本运营方作用范围内"})
                    booking.pop("owner", None)  # 内部人员编号不离开服务端
                    return self._send(200, booking)
                self._send(404, {"error": "not_found"})
            except PermissionError as exc:
                self._send(401, {"error": "unauthorized", "message": str(exc)})
            except Exception as exc:
                self._exc(exc)

        def do_POST(self):
            parts = urlsplit(self.path)
            try:
                body = read_json(self)
                if parts.path == "/offers":
                    return self._send(201, migration.create_offer(
                        body["booking"], body["recipient"], body["client_id"]))
                if parts.path.startswith("/offers/") and \
                        parts.path.endswith("/confirm"):
                    offer_id = parts.path[len("/offers/"):-len("/confirm")]
                    _, session = self._authed_session(body)
                    return self._send(200, migration.confirm(offer_id, session))
                if parts.path.startswith("/offers/") and \
                        parts.path.endswith("/refresh"):
                    offer_id = parts.path[len("/offers/"):-len("/refresh")]
                    return self._send(200, migration.refresh_offer(offer_id))
                if parts.path.startswith("/bookings/") and \
                        parts.path.endswith("/rebook/begin"):
                    booking_id = parts.path[len("/bookings/"):-len("/rebook/begin")]
                    _, session = self._authed_session(body)
                    return self._send(200,
                                      migration.begin_rebook(booking_id, session))
                if parts.path.startswith("/bookings/") and \
                        parts.path.endswith("/rebook/complete"):
                    booking_id = parts.path[len("/bookings/"):-len("/rebook/complete")]
                    _, session = self._authed_session(body)
                    return self._send(200, migration.complete_rebook(
                        booking_id, session, body["new_time"],
                        body.get("new_resource")))
                if parts.path == "/operator/view":
                    _, session = self._authed_session(body)
                    return self._send(200, migration.operator_view(session))
                if parts.path.startswith("/bookings/") and \
                        parts.path.endswith("/legacy"):
                    booking_id = parts.path[len("/bookings/"):-len("/legacy")]
                    _, session = self._authed_session(body)
                    return self._send(
                        200, migration.legacy_view(booking_id, session))
                self._send(404, {"error": "not_found"})
            except PermissionError as exc:
                self._send(401, {"error": "unauthorized", "message": str(exc)})
            except Exception as exc:
                self._exc(exc)
    return Handler


def make_admin_handler(admin):
    class Handler(_Base):
        def do_GET(self):
            parts = urlsplit(self.path)
            token = self._bearer()
            try:
                if parts.path.startswith("/audit/"):
                    booking_id = parts.path[len("/audit/"):]
                    return self._send(
                        200, admin.booking_audit(token, booking_id))
                if parts.path == "/registry":
                    return self._send(200, admin.registry_snapshot(token))
                self._send(404, {"error": "not_found"})
            except Exception as exc:
                self._exc(exc)
    return Handler


def serve(handler, port):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    server.allow_reuse_address = True
    return server
