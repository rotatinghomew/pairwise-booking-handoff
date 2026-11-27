"""核对本机依赖方联调所需的 RSA 签名能力。"""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from source_reader import Source


def run(*args):
    return subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


class IssuerMaterialTest(unittest.TestCase):
    def test_rsa_sha256_supported(self):
        sources = Source(Path(__file__).resolve().parents[1] / "inputs")
        self.assertEqual(sources.fetch("login", "local-issuer")["id_token_signing_alg"], "RS256")
        with TemporaryDirectory() as temp:
            path = Path(temp)
            private = path / "local.key"
            public = path / "local.pem"
            content = path / "plain"
            signed = path / "signature"
            content.write_bytes(b"local identity provider transport")
            run("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", private)
            run("pkey", "-in", private, "-pubout", "-out", public)
            run("dgst", "-sha256", "-sign", private, "-out", signed, content)
            self.assertIn(b"Verified OK",
                          run("dgst", "-sha256", "-verify", public, "-signature", signed, content).stdout)
