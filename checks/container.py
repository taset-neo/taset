"""Exercise the packaged hosted MCP service through a loopback-published container."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def verify(image):
    issuer = "https://identity.example.invalid"
    resource = "https://taset.example.invalid/mcp"
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with tempfile.TemporaryDirectory() as tmp:
        pem = Path(tmp) / "issuer.pem"
        pem.write_bytes(
            key.public_key().public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        )
        cid = docker(
            "run",
            "--detach",
            "--rm",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "--tmpfs",
            "/var/lib/taset:uid=10001,gid=10001,mode=700",
            "-p",
            "127.0.0.1::8801",
            "--mount",
            f"type=bind,source={pem},target=/issuer.pem,readonly",
            image,
            "serve-mcp",
            "--listen",
            "0.0.0.0",
            "--issuer",
            issuer,
            "--resource",
            resource,
            "--subject",
            "reader",
            "--public-key",
            "/issuer.pem",
        )
        try:
            port = docker("port", cid, "8801/tcp").split(":")[-1]

            def call(method, params, token=None):
                headers = {
                    "Host": "taset.example.invalid",
                    "Content-Type": "application/json",
                    "Accept": "application/json, text/event-stream",
                }
                if token:
                    headers["Authorization"] = "Bearer " + token
                data = json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
                ).encode()
                req = Request(
                    f"http://127.0.0.1:{port}/mcp", data=data, headers=headers
                )
                with urlopen(req, timeout=4) as res:
                    return json.load(res)

            for _ in range(40):
                try:
                    call("tools/list", {})
                except HTTPError as e:
                    assert e.code == 401
                    break
                except (OSError, URLError):
                    time.sleep(0.25)
                else:
                    raise AssertionError("unexpected unauthenticated response")
            else:
                raise RuntimeError("server startup timed out")
            docker(
                "exec",
                cid,
                "taset",
                "note",
                "public",
                "orchid ledger",
                "--share-with-agent",
            )
            docker("exec", cid, "taset", "note", "private", "orchid confidential")
            now = int(time.time())
            access = jwt.encode(
                {
                    "iss": issuer,
                    "aud": resource,
                    "sub": "reader",
                    "iat": now,
                    "exp": now + 60,
                    "scope": "taset.read",
                    "client_id": "fixture",
                },
                key,
                algorithm="RS256",
            )
            reply = call(
                "tools/call",
                {"name": "context_search", "arguments": {"query": "orchid"}},
                access,
            )
            packet = reply["result"]["structuredContent"]
            assert [i["text"] for i in packet["items"]] == ["orchid ledger"], packet
            print("Container passed anonymous denial and authorized scoped retrieval.")
        finally:
            docker("stop", "-t", "1", cid)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("image")
    verify(parser.parse_args().image)
