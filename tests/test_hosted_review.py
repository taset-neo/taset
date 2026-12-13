import http.client
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


class HostedOwnerTest(unittest.TestCase):
    def test_browser_proxy_identity_is_required_on_each_call(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        origin = "https://desk.example"
        issuer = "https://identity.example"
        now = int(time.time())
        claims = {
            "iss": issuer,
            "aud": origin,
            "sub": "owner",
            "scope": "taset.owner",
            "client_id": "review-proxy",
            "iat": now,
            "exp": now + 60,
        }
        with tempfile.TemporaryDirectory() as tmp:
            pub = Path(tmp) / "idp.pub"
            pub.write_bytes(
                key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "taset_neo.cli",
                    "--home",
                    tmp,
                    "serve-review",
                    "--issuer",
                    issuer,
                    "--subject",
                    "owner",
                    "--origin",
                    origin,
                    "--public-key",
                    str(pub),
                    "--port",
                    "0",
                ],
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                port = int(proc.stdout.readline().split()[-1])

                def request(method, path, token=None, body=None, **extra):
                    headers = {"Host": "desk.example", **extra}
                    if token:
                        headers["X-Forwarded-Access-Token"] = token
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
                    try:
                        c.request(method, path, body, headers)
                        resp = c.getresponse()
                        return resp.status, resp.read()
                    finally:
                        c.close()

                for overrides in (
                    {"sub": "other"},
                    {"scope": "taset.read"},
                    {"aud": "elsewhere"},
                    {"exp": now - 1},
                ):
                    tok = jwt.encode({**claims, **overrides}, key, algorithm="RS256")
                    self.assertEqual(request("GET", "/session", tok)[0], 403)
                self.assertEqual(request("GET", "/session")[0], 403)
                token = jwt.encode(claims, key, algorithm="RS256")
                status, body = request("GET", "/session", token)
                self.assertEqual(status, 200)
                csrf = json.loads(body)["capability"]
                args = {"Origin": origin, "X-Taset-Review": csrf}
                body = json.dumps(
                    {"op": "note", "name": "fixture", "text": "synthetic desk"}
                )
                self.assertEqual(request("POST", "/api", None, body, **args)[0], 403)
                self.assertEqual(
                    request(
                        "POST",
                        "/api",
                        token,
                        body,
                        **{**args, "Origin": "https://other.example"},
                    )[0],
                    403,
                )
                self.assertEqual(request("POST", "/api", token, body, **args)[0], 200)
                _, state = request("POST", "/api", token, '{"op":"state"}', **args)
                self.assertEqual(json.loads(state)["location"], "hosted")
                self.assertEqual(json.loads(state)["sources"][0]["name"], "fixture")
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                proc.stdout.close()
