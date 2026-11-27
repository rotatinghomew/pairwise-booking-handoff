"""由 inputs/ 联调资料装配整套本地服务（不含传输层，便于直接单测）。"""
import json
from pathlib import Path

from .bookings import BookingStore
from .clock import Clock
from .identities import IdentityProvider
from .migration import MigrationService
from .registry import Registry
from .relying import RelyingParty
from .admin import AdminService


DEFAULT_PORTS = {
    "idp": 8180,
    "park-original": 8181,
    "red-booking": 8182,
    "red-mobile": 8183,
    "blue-booking": 8184,
    "migration": 8190,
    "admin": 8191,
}


def load_inputs(inputs_dir):
    base = Path(inputs_dir)
    data = {}
    for name in ("relying", "login", "bookings", "claims"):
        with (base / f"{name}.json").open(encoding="utf-8") as stream:
            data[name] = json.load(stream)
    return data


class Assembly:
    """装配后的服务集合，测试与 HTTP 层共用同一组对象。"""

    def __init__(self, inputs_dir, ports=None, admin_token="park-admin-demo-token"):
        data = load_inputs(inputs_dir)
        self.inputs = data
        self.clock = Clock(start=0)
        self.registry = Registry(data["relying"])
        issuer_config = data["login"]["local-issuer"]
        self.idp = IdentityProvider(
            issuer_config, data["login"], self.registry, self.clock)
        self.bookings = BookingStore(data["bookings"])
        self.bookings._clock_now = self.clock.now

        ports = {**DEFAULT_PORTS, **(ports or {})}
        self.ports = ports
        self.rps = {}
        self.transport_maps = {}
        # 每个登记客户端建一个 RP；同扇区客户端共享身份域但会话独立。
        for row in self.registry.all_rows():
            client_id = row["client"]
            if client_id in self.rps:
                continue
            port = ports[client_id]
            loopback = f"http://127.0.0.1:{port}"
            mapping = {}
            for reg in self.registry.rows_for(client_id):
                mapping[reg["callback"]] = loopback + "/callback"
            self.transport_maps[client_id] = mapping
            self.rps[client_id] = RelyingParty(
                client_id, row["operator"], self.idp, self.registry,
                self.clock, loopback, mapping)

        self.migration = MigrationService(
            self.bookings, self.idp, self.registry, self.rps, self.clock)
        self.admin = AdminService(
            self.migration, self.bookings, admin_token)
        self.ports = ports

    def rp(self, client_id):
        return self.rps[client_id]

    # -- 演练剧本辅助：在同一进程里走完整浏览器跳转 -------------------------
    def login_flow(self, client_id, login_id):
        """模拟用户在某 RP 完成一次完整授权码往返，返回会话号。"""
        rp = self.rps[client_id]
        started = rp.start_login(login_id)
        from urllib.parse import urlsplit, parse_qs
        query = parse_qs(urlsplit(started["redirect"]).query)
        session_id, _ = rp.handle_callback(query["code"][0], query["state"][0])
        return session_id
