import asyncio
import tempfile
import time
import unittest
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization

from taset_neo.store import Store
from taset_neo.remote import create


class Policy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(self.tmp.name, "team")
        self.addCleanup(self.s.db.close)

    def test_scope_expiry_contradiction_and_scrub(self):
        def add(value, task, ends=None):
            return self.s.ingest(
                "format",
                [
                    {
                        "claim": "format",
                        "locator": "note",
                        "text": "format " + value,
                        "task": task,
                        "expires": ends,
                    }
                ],
                value,
                True,
                "preference",
            )

        add("bullets", "")
        add("table", "incident", time.time() + 8)
        packet = self.s.search("format", task="incident")
        self.assertEqual(len(packet["items"]), 2)
        self.assertEqual(len(self.s.search("format", task="other")["items"]), 1)
        ref = next(i["citation"] for i in packet["items"] if i["task"])
        with self.assertRaises(ValueError):
            self.s.evidence(ref, True)
        with patch("taset_neo.store.time.time", return_value=time.time() + 20):
            with self.assertRaises(ValueError):
                self.s.evidence(ref, True, "incident")
        add("paragraph", "")
        self.assertEqual(self.s.search("format")["status"], "disputed")
        self.s.ingest(
            "test",
            [{"text": "atlas password=placeholder", "locator": "line"}],
            "key",
            True,
        )
        self.assertNotIn(
            "placeholder", self.s.search("atlas", agent=True)["items"][0]["text"]
        )
        self.assertFalse(self.s.search("placeholder")["items"])

    def test_authenticated_http_contract(self):
        private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        issuer = "https://id.example"
        resource = "https://memory.example/mcp"
        mcp = create(self.s, issuer, resource, "alice", public, 8870)
        app = mcp.streamable_http_app()
        claims = {
            "iss": issuer,
            "aud": resource,
            "sub": "alice",
            "scope": "taset.read",
            "client_id": "agent",
            "iat": int(time.time()),
            "exp": int(time.time()) + 120,
        }

        def token(**kw):
            return jwt.encode({**claims, **kw}, private, algorithm="RS256")

        async def run():
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="https://memory.example",
                ) as client,
            ):
                rpc = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                for auth in [
                    None,
                    token(sub="bob"),
                    token(aud="elsewhere"),
                    token(scope="other"),
                    token(exp=int(time.time()) - 1),
                    token(),
                ]:
                    headers = {"Accept": "application/json, text/event-stream"}
                    if auth:
                        headers["Authorization"] = "Bearer " + auth
                    response = await client.post("/mcp", headers=headers, json=rpc)
                    if auth == token():
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertEqual(
                            {x["name"] for x in response.json()["result"]["tools"]},
                            {"context_search", "evidence_read", "context_packet", "memory_status"},
                        )
                    else:
                        self.assertIn(response.status_code, (401, 403))

        asyncio.run(run())
