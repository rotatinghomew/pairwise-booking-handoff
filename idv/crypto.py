"""本机身份端的 RS256 密钥与 JWT 签发/校验。

优先使用 ``cryptography``（OpenSSL 3 后端）；联调机若只有 OpenSSL 命令行，
则通过 ``openssl genpkey / dgst`` 回退，签名载荷仍是标准 RS256 JWT。
密钥不落盘到仓库，启动时在内存生成。
"""
import base64
import json
import os
import subprocess


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text):
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


class SigningError(Exception):
    pass


try:  # pragma: no cover - 取决于运行环境装了哪个后端
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa

    _HAVE_CRYPTOGRAPHY = True
except Exception:  # pragma: no cover
    _HAVE_CRYPTOGRAPHY = False


class IssuerKey:
    """一套只在本机内存存在的 RS256 签发密钥。"""

    alg = "RS256"

    def __init__(self):
        self._pem_private = None
        if _HAVE_CRYPTOGRAPHY:
            self._key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            numbers = self._key.private_numbers().public_numbers
            self._jwk = {
                "kty": "RSA",
                "use": "sig",
                "alg": self.alg,
                "kid": "local-rs256-1",
                "n": _b64url(int.to_bytes(numbers.n, (numbers.n.bit_length() + 7) // 8, "big")),
                "e": _b64url(int.to_bytes(numbers.e, (numbers.e.bit_length() + 7) // 8, "big")),
            }
        else:  # pragma: no cover - OpenSSL 命令行回退
            self._key = None
            gen = subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA",
                 "-pkeyopt", "rsa_keygen_bits:2048"],
                check=True, capture_output=True,
            )
            self._pem_private = gen.stdout
            pub = subprocess.run(
                ["openssl", "pkey", "-pubout"],
                input=self._pem_private, check=True, capture_output=True,
            ).stdout
            n, e = _read_rsa_public_der(pub)
            self._jwk = {
                "kty": "RSA", "use": "sig", "alg": self.alg,
                "kid": "local-rs256-1",
                "n": _b64url(n), "e": _b64url(e),
            }

    @property
    def kid(self):
        return self._jwk["kid"]

    def public_jwks(self):
        return {"keys": [dict(self._jwk)]}

    def sign(self, payload):
        header = {"alg": self.alg, "kid": self.kid, "typ": "JWT"}
        head = _b64url(json.dumps(header, separators=(",", ":")).encode())
        body = _b64url(json.dumps(payload, separators=(",", ":"),
                                 ensure_ascii=False).encode())
        signing_input = f"{head}.{body}".encode("ascii")
        if _HAVE_CRYPTOGRAPHY:
            signature = self._key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        else:  # pragma: no cover
            signature = _openssl_cli_sign(self._pem_private, signing_input)
        return f"{head}.{body}.{_b64url(signature)}"

    def verify(self, token, at=None):
        """校验签名并返回头部与载荷；签名失败即拒绝，不做任何降级。"""
        try:
            head_b, body_b, sig_b = token.split(".")
            header = json.loads(_b64url_decode(head_b))
            payload = json.loads(_b64url_decode(body_b))
            signature = _b64url_decode(sig_b)
        except Exception as exc:
            raise SigningError(f"令牌结构不合法: {exc}") from exc
        if header.get("alg") != self.alg or header.get("kid") != self.kid:
            raise SigningError("令牌 alg/kid 与本机身份端不符")
        signing_input = f"{head_b}.{body_b}".encode("ascii")
        if _HAVE_CRYPTOGRAPHY:
            from cryptography.exceptions import InvalidSignature
            try:
                self._key.public_key().verify(
                    signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            except InvalidSignature as exc:
                raise SigningError("RS256 签名校验失败") from exc
        else:  # pragma: no cover
            if not _openssl_cli_verify(self._pem_private, signing_input, signature):
                raise SigningError("RS256 签名校验失败")
        return header, payload


def _openssl_cli_sign(private_pem, signing_input):  # pragma: no cover
    import tempfile
    with tempfile.NamedTemporaryFile() as key_file, \
            tempfile.NamedTemporaryFile() as data_file, \
            tempfile.NamedTemporaryFile() as sig_file:
        key_file.write(private_pem)
        key_file.flush()
        data_file.write(signing_input)
        data_file.flush()
        subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_file.name,
             "-out", sig_file.name, data_file.name],
            check=True, capture_output=True,
        )
        return sig_file.read()


def _openssl_cli_verify(private_pem, signing_input, signature):  # pragma: no cover
    import tempfile
    with tempfile.NamedTemporaryFile() as key_file, \
            tempfile.NamedTemporaryFile() as data_file, \
            tempfile.NamedTemporaryFile() as sig_file, \
            tempfile.NamedTemporaryFile() as pub_file:
        key_file.write(private_pem)
        key_file.flush()
        subprocess.run(
            ["openssl", "pkey", "-in", key_file.name, "-pubout", "-out", pub_file.name],
            check=True, capture_output=True)
        data_file.write(signing_input)
        data_file.flush()
        sig_file.write(signature)
        sig_file.flush()
        result = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", pub_file.name,
             "-signature", sig_file.name, data_file.name],
            capture_output=True,
        )
        return result.returncode == 0


def _read_der_length(blob, offset):  # pragma: no cover
    first = blob[offset]
    offset += 1
    if first < 0x80:
        return first, offset
    count = first & 0x7F
    return int.from_bytes(blob[offset:offset + count], "big"), offset + count


def _read_rsa_public_der(public_pem):  # pragma: no cover
    """从 SPKI PEM 中取出 RSA 模数 n 与指数 e 的原始字节。"""
    der = subprocess.run(
        ["openssl", "pkey", "-pubin", "-outform", "DER"],
        input=public_pem, check=True, capture_output=True,
    ).stdout
    offset = 0
    # 外层 SEQUENCE
    assert der[offset] == 0x30
    _, offset = _read_der_length(der, offset + 1)
    # AlgorithmIdentifier SEQUENCE
    assert der[offset] == 0x30
    alg_len, alg_start = _read_der_length(der, offset + 1)
    offset = alg_start + alg_len
    # BIT STRING
    assert der[offset] == 0x03
    bit_len, offset = _read_der_length(der, offset + 1)
    offset += 1  # 未用位数字节
    # 内层 RSAPublicKey SEQUENCE
    assert der[offset] == 0x30
    _, offset = _read_der_length(der, offset + 1)
    assert der[offset] == 0x02
    n_len, n_start = _read_der_length(der, offset + 1)
    n_bytes = der[n_start:n_start + n_len].lstrip(b"\x00")
    offset = n_start + n_len
    assert der[offset] == 0x02
    e_len, e_start = _read_der_length(der, offset + 1)
    e_bytes = der[e_start:e_start + e_len].lstrip(b"\x00")
    return n_bytes, e_bytes


def new_token_id():
    return _b64url(os.urandom(18))
