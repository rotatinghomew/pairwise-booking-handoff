"""本机身份端（OpenID Provider 核心，不含传输层）。

职责边界：

1. 只承认“经过验证的登录”事实（``login.json`` 中的 verified 记录），
   每条登录绑定到当时出示的客户端与登记修订；
2. 授权码只在一次登录内签发，绑定客户端、回调、state、nonce，且一次性；
3. 对外只公布按扇区派生的成对主体（pairwise sub），内部人员编号
   （issuer subject）绝不进入发给依赖方的令牌；
4. 同一扇区内获准共用身份的客户端拿到同一 sub，跨扇区得到互不相同、
   无法互相推导的 sub；
5. 主体关联只能由身份端解释（:meth:`IdentityProvider.resolve_subject`），
   该接口仅供内部认领服务调用，运营端没有任何入口可以枚举或比对。
"""
import hashlib
import hmac
import os

from .crypto import IssuerKey, _b64url, new_token_id
from .registry import RegistryError


class IdPError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def pairwise_subject(internal_subject, sector, namespace):
    """由内部主体与扇区派生成对主体。

    派生命令空间（身份端密钥）不公开；同一扇区稳定、跨扇区不可关联，
    运营方拿到的只是不透明字符串。
    """
    material = b"pairwise-v1|" + sector.encode("utf-8") + b"|" + internal_subject.encode("utf-8")
    digest = hmac.new(namespace, material, hashlib.sha256).digest()
    return "pairwise-" + _b64url(digest)


class Login:
    """一次经过验证的登录事实。"""

    def __init__(self, record_id, issuer, internal_subject, display,
                 client_id, verification, at):
        self.record_id = record_id
        self.issuer = issuer
        self.internal_subject = internal_subject
        self.display = display
        self.client_id = client_id
        self.verification = verification
        self.at = at

    @property
    def verified(self):
        return self.verification == "verified"


class _AuthorizationCode:
    def __init__(self, code, login, sector, redirect_uri, state, nonce, issued_at):
        self.code = code
        self.login = login
        self.sector = sector
        self.redirect_uri = redirect_uri
        self.state = state
        self.nonce = nonce
        self.issued_at = issued_at
        self.used = False


class IdentityProvider:
    def __init__(self, issuer_config, login_rows, registry, clock, key=None):
        self.issuer = issuer_config["issuer"]
        self.namespace = issuer_config.get("subject_namespace", "park").encode("utf-8")
        self.code_lifetime = int(issuer_config.get("code_lifetime_s", 45))
        self.token_lifetime = int(issuer_config.get("id_token_lifetime_s", 90))
        self.registry = registry
        self.clock = clock
        self.key = key or IssuerKey()
        self._logins = {}          # record_id -> Login
        self._codes = {}           # code -> _AuthorizationCode
        self._seed(login_rows)

    def _seed(self, login_rows):
        for record_id, row in login_rows.items():
            if "verification" not in row:
                continue  # local-issuer 等配置条目不是登录事实
            self._logins[record_id] = Login(
                record_id, row["issuer"], row["subject"], row.get("display", ""),
                row["client"], row["verification"], row["at"],
            )

    # -- 演练辅助：登记一次新的本人登录 -----------------------------------
    def record_login(self, record_id, internal_subject, display, client_id, at=None):
        login = Login(record_id, self.issuer, internal_subject, display,
                      client_id, "verified", self.clock.now() if at is None else at)
        self._logins[record_id] = login
        return login

    def login(self, record_id):
        return self._logins.get(record_id)

    def subject_for(self, internal_subject, sector):
        return pairwise_subject(internal_subject, sector, self.namespace)

    def jwks(self):
        return self.key.public_jwks()

    # -- 授权端点 -----------------------------------------------------------
    def authorize(self, login_id, client_id, redirect_uri, state, nonce):
        """以某次已验证登录为前提签发授权码。

        关键约束：登录必须是 *本客户端* 完成的；在旧客户端（park-original）
        进入过预约页，不构成对新客户端的识别授权。
        """
        at = self.clock.now()
        login = self._logins.get(login_id)
        if login is None or not login.verified:
            raise IdPError("access_denied", "没有找到经过验证的本人登录")
        if login.client_id != client_id:
            raise IdPError("access_denied",
                           "该登录不属于本次请求的客户端，不能据此识别用户")
        try:
            entry = self.registry.require_callback(client_id, redirect_uri, at)
        except RegistryError as exc:
            raise IdPError("invalid_request", str(exc)) from exc
        code = _b64url(os.urandom(24))
        self._codes[code] = _AuthorizationCode(
            code, login, entry["sector"], redirect_uri, state, nonce, at)
        return {"code": code, "state": state, "redirect_uri": redirect_uri}

    # -- 令牌端点 -----------------------------------------------------------
    def exchange(self, code, client_id, redirect_uri):
        at = self.clock.now()
        grant = self._codes.get(code)
        # 授权码一次性：已使用（包括被另一次登录/另一个客户端重放）即拒绝。
        if grant is None or grant.used:
            raise IdPError("invalid_grant", "授权码不存在或已经被使用")
        grant.used = True
        if at - grant.issued_at > self.code_lifetime:
            raise IdPError("invalid_grant", "授权码已过期")
        if grant.login.client_id != client_id:
            raise IdPError("invalid_grant", "授权码绑定的客户端与换码客户端不一致")
        if grant.redirect_uri != redirect_uri:
            raise IdPError("invalid_grant", "换码回调与授权时登记的回调不一致")
        try:
            self.registry.require_callback(client_id, redirect_uri, at)
        except RegistryError as exc:
            raise IdPError("invalid_grant", str(exc)) from exc

        sub = self.subject_for(grant.login.internal_subject, grant.sector)
        claims = {
            "iss": self.issuer,
            "sub": sub,
            "aud": client_id,
            "nonce": grant.nonce,
            "auth_time": grant.login.at,
            "login_id": grant.login.record_id,       # 便于演练追溯，非内部主体
            "sector": grant.sector,
            "iat": at,
            "exp": at + self.token_lifetime,
        }
        id_token = self.key.sign(claims)
        return {
            "access_token": new_token_id(),
            "token_type": "Bearer",
            "expires_in": self.token_lifetime,
            "id_token": id_token,
        }

    def verify_id_token(self, token, expected_client, expected_nonce, at=None):
        """依赖方回调时做完整校验：签名、受众、时效、nonce。"""
        at = self.clock.now() if at is None else at
        _, claims = self.key.verify(token)
        if claims.get("iss") != self.issuer:
            raise IdPError("invalid_token", "令牌签发者不符")
        if claims.get("aud") != expected_client:
            raise IdPError("invalid_token", "令牌受众不是本依赖方")
        if claims.get("nonce") != expected_nonce:
            raise IdPError("invalid_token", "nonce 与发起登录时不一致")
        if not claims.get("iat") <= at < claims.get("exp", -1):
            raise IdPError("invalid_token", "令牌不在有效期内")
        return claims

    # -- 主体关联解释（仅内部） ---------------------------------------------
    def resolve_subject(self, sub, sector):
        """把某扇区的成对主体解释回内部人员编号。

        只有身份端能做这层映射；不提供“列出全部关联”的接口，调用方必须
        给出具体 sub 与所属扇区，跨扇区的 sub 在此直接解析失败。
        """
        for login in self._logins.values():
            candidate = self.subject_for(login.internal_subject, sector)
            if hmac.compare_digest(candidate, sub):
                return login.internal_subject
        raise IdPError("invalid_token", "该扇区下不存在此主体，或主体跨扇区使用")
