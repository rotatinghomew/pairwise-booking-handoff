"""通用 OIDC 依赖方应用（运营方侧的 RP）。

每个运营入口是一个 :class:`RelyingParty` 实例，各自只持有身份端发给
*本客户端* 的登录会话。RP 不保存也从不索取内部人员编号，只认识本扇区
的成对主体。

授权码流程在本机闭环：``.invalid`` 回调通过显式的回环映射表改写为本机
RP 端口，映射只决定数据包送到哪里，登记名录仍然逐条核对原始回调 URI。
"""
import secrets

from .identities import IdPError
from .registry import RegistryError


class RelyingParty:
    def __init__(self, client_id, operator, idp, registry, clock,
                 loopback_base, transport_map=None):
        self.client_id = client_id
        self.operator = operator
        self.idp = idp
        self.registry = registry
        self.clock = clock
        self.loopback_base = loopback_base.rstrip("/")
        # 登记回调 URI -> 本机回环路径（演练传输映射，不参与信任判断）
        self.transport_map = dict(transport_map or {})
        self._states = {}          # state -> (nonce, redirect_uri)
        self._sessions = {}        # session_id -> 登录会话

    # -- 发起登录 -----------------------------------------------------------
    def start_login(self, login_id):
        at = self.clock.now()
        entry = self.registry.effective(self.client_id, at)
        if entry["operator"] != self.operator:
            raise RegistryError("登记的运营归属与本依赖方不符")
        redirect_uri = entry["callback"]
        state = secrets.token_urlsafe(18)
        nonce = secrets.token_urlsafe(18)
        self._states[state] = (nonce, redirect_uri)
        result = self.idp.authorize(
            login_id, self.client_id, redirect_uri, state, nonce)
        target = self.transport_map.get(redirect_uri,
                                        self.loopback_base + "/callback")
        return {
            "auth_session": state,
            "redirect": f"{target}?code={result['code']}&state={state}",
            "registered_callback": redirect_uri,
        }

    # -- 回调与换码 ---------------------------------------------------------
    def handle_callback(self, code, state):
        at = self.clock.now()
        if state not in self._states:
            raise IdPError("invalid_request", "state 无法识别，拒绝本次回调")
        nonce, redirect_uri = self._states.pop(state)
        # 再次确认此刻该回调仍在有效登记中（停用/改回调后旧往返立即失效）。
        self.registry.require_callback(self.client_id, redirect_uri, at)
        token = self.idp.exchange(code, self.client_id, redirect_uri)
        claims = self.idp.verify_id_token(
            token["id_token"], self.client_id, nonce, at=at)
        if claims["sector"] != self.registry.effective(self.client_id, at)["sector"]:
            raise IdPError("invalid_token", "令牌扇区与当前登记扇区不一致")
        session_id = secrets.token_urlsafe(24)
        self._sessions[session_id] = {
            "sub": claims["sub"],
            "sector": claims["sector"],
            "login_id": claims["login_id"],
            "claims": claims,
            "id_token": token["id_token"],
            "authenticated_at": at,
            "client_id": self.client_id,
        }
        return session_id, self._sessions[session_id]

    def session(self, session_id):
        session = self._sessions.get(session_id)
        if session is None:
            raise IdPError("access_denied", "没有本依赖方的登录会话")
        return session

    def rebind_loopback(self, loopback_base):
        """服务器在端口 0 上启动后，用实际端口重建回环传输映射。"""
        self.loopback_base = loopback_base.rstrip("/")
        for callback in list(self.transport_map):
            self.transport_map[callback] = self.loopback_base + "/callback"

    def logout(self, session_id):
        self._sessions.pop(session_id, None)

    def whoami(self, session_id):
        """运营方从自己的 RP 能看到的全部身份信息：仅本扇区成对主体。"""
        session = self.session(session_id)
        return {
            "operator": self.operator,
            "client_id": self.client_id,
            "sector": session["sector"],
            "sub": session["sub"],
            "login_id": session["login_id"],
            "authenticated_at": session["authenticated_at"],
        }
