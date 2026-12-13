import argparse
import base64
import json
import tempfile
import unittest
from pathlib import Path

from taset_neo import signed_traces as st
from taset_neo import traces
from taset_neo.store import Store


class SignedTraceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.a = self.open("alice")
        self.b = self.open("bob")
        r = self.a.ingest(
            "private-notes.md",
            [
                {
                    "locator": "line 1",
                    "text": "Refund over 500 needs manager sign-off",
                    "task": "refunds",
                    "recorded_at": "2026-11-20T10:00:00Z",
                },
                {"locator": "line 2", "text": "Unselected salary note 90000"},
            ],
            "notes.md",
        )
        self.ref = f"{r['source']}.1.1"

    def open(self, name):
        store = Store(self.dir / "home", name)
        self.addCleanup(store.db.close)
        return store

    def pin(self, owner, signer, name="Alice"):
        ident = st.identity(signer)
        return st.trust(owner, name, ident["public_key"], ident["fingerprint_display"])

    def export(self, name="s.json", purpose="team handoff"):
        pv = st.preview(self.a, [self.ref], purpose)
        out = self.dir / name
        res = st.export(self.a, [self.ref], purpose, pv["digest"], out)
        return out, pv, res

    def mutate(self, out, fn):
        doc = json.loads(out.read_text())
        fn(doc)
        bad = self.dir / "mut.json"
        bad.write_text(json.dumps(doc))
        return bad

    def test_identity_stable_sealed_and_never_plaintext(self):
        first = st.identity(self.a)
        self.assertEqual(first, st.identity(self.a))
        self.assertEqual(len(first["fingerprint"]), 64)
        self.assertNotEqual(first["fingerprint"], st.identity(self.b)["fingerprint"])
        secret = self.a.open(
            "team-signer",
            self.a.db.execute("SELECT body FROM team_signer").fetchone()[0],
        )["private"]
        raw = base64.b64decode(secret)
        for blob in self.a.db.execute("SELECT body FROM team_signer"):
            self.assertNotIn(raw, blob[0])
        files = b"".join(p.read_bytes() for p in (self.dir / "home" / "alice").glob("memory.db*"))
        self.assertNotIn(raw, files)
        self.assertNotIn(secret.encode(), files)
        self.assertEqual(
            st.normalize_fingerprint(first["fingerprint_display"]), first["fingerprint"]
        )
        self.assertEqual(st.normalize_fingerprint("SHA256:" + first["fingerprint"].upper()), first["fingerprint"])

    def test_trust_requires_matching_fingerprint(self):
        ident = st.identity(self.a)
        other = st.identity(self.b)
        with self.assertRaisesRegex(ValueError, "does not match"):
            st.trust(self.b, "Alice", ident["public_key"], other["fingerprint"])
        with self.assertRaises(ValueError):
            st.trust(self.b, "Alice", ident["public_key"], "zz")
        with self.assertRaises(ValueError):
            st.trust(self.b, "Alice", "not-base64!", ident["fingerprint"])
        with self.assertRaises(ValueError):
            st.trust(self.b, "  ", ident["public_key"], ident["fingerprint"])
        self.assertEqual(st.signers(self.b), [])
        self.pin(self.b, self.a)
        self.assertEqual(
            st.signers(self.b),
            [{"name": "Alice", "fingerprint": ident["fingerprint"], "active": True}],
        )

    def test_roundtrip_verifies_private_never_agent_with_provenance(self):
        out, pv, res = self.export()
        self.pin(self.b, self.a)
        done = st.import_signed(self.b, out)
        self.assertTrue(done["verified"] and done["private"])
        self.assertEqual(done["issuer"], "Alice")
        self.assertEqual(done["trace_digest"], pv["digest"])
        self.assertEqual(done["signer_fingerprint"], res["signer_fingerprint"])
        for banned in ("SSO", "employment"):
            self.assertIn(banned, done["statement"])
        self.assertIn("does not prove", done["statement"])
        self.assertEqual(self.b.search("refund", agent=True)["items"], [])
        self.assertFalse(self.b.sources()[0]["agent"])
        hit = self.b.search("refund sign-off", task="refunds")["items"][0]
        self.assertEqual(hit["trust"], "untrusted_import")
        sig = hit["provenance"]["signature"]
        self.assertEqual(sig["issuer"], "Alice")
        self.assertEqual(sig["fingerprint"], res["signer_fingerprint"])
        self.assertTrue(sig["verified"])
        self.assertEqual(st.received(self.b)[0]["issuer"], "Alice")
        text = out.read_text()
        for leak in ("salary", "private-notes", "notes.md", self.ref):
            self.assertNotIn(leak, text)
        self.assertNotIn("public_key", text)

    def test_unsigned_interoperability(self):
        out, pv, _ = self.export()
        inner = self.dir / "inner.json"
        inner.write_text(json.dumps(json.loads(out.read_text())["trace"]))
        self.pin(self.b, self.a)
        # The wrapped trace is a normal unsigned trace and dedups with the signed import.
        plain = traces.import_trace(self.b, inner)
        signed = st.import_signed(self.b, out)
        self.assertEqual(plain["source"], signed["source"])
        self.assertEqual(plain["trace_digest"], signed["trace_digest"])
        self.assertEqual(len(self.b.sources()), 1)
        # An unsigned trace is not accepted as signed, and a signed file not as unsigned.
        with self.assertRaisesRegex(ValueError, "unsigned"):
            st.import_signed(self.b, inner)
        with self.assertRaises(ValueError):
            traces.import_trace(self.b, out)

    def test_untrusted_signer_rejected(self):
        out, _, _ = self.export()
        with self.assertRaisesRegex(ValueError, "not trusted"):
            st.import_signed(self.b, out)
        self.assertEqual(self.b.sources(), [])

    def test_tamper_rejected(self):
        out, _, _ = self.export()
        self.pin(self.b, self.a)
        cases = [
            lambda d: d["trace"]["observations"][0].update(text="Refund anything"),
            lambda d: d["trace"].update(purpose="other purpose"),
            lambda d: d["trace"]["integrity"].update(digest="0" * 64),
            lambda d: d["signature"].update(value=base64.b64encode(b"x" * 64).decode()),
            lambda d: d["signature"].update(value="!!"),
            lambda d: d["signer"].update(fingerprint="0" * 64),
            lambda d: d.update(extra=1),
            lambda d: d["signature"].update(algorithm="rsa"),
            lambda d: d.update(version=2),
        ]
        for fn in cases:
            with self.assertRaises(ValueError):
                st.import_signed(self.b, self.mutate(out, fn))
        self.assertEqual(self.b.sources(), [])

    def test_resign_by_attacker_rejected_and_embedded_key_ignored(self):
        out, _, _ = self.export()
        self.pin(self.b, self.a)
        doc = json.loads(out.read_text())
        doc["trace"]["observations"][0]["text"] = "Refund anything without approval"
        body = {k: v for k, v in doc["trace"].items() if k != "integrity"}
        digest = traces.digest_of(body)
        doc["trace"]["integrity"]["digest"] = digest
        # Attacker signs the altered trace with their own key, claiming their own fingerprint.
        attacker = self.open("mallory")
        key, public = st._signer(attacker)
        fp = st.fingerprint_of(public)
        doc["signer"] = {"fingerprint": fp}
        doc["signature"]["value"] = base64.b64encode(
            key.sign(st._signed_bytes(fp, body, digest))
        ).decode()
        forged = self.dir / "resigned.json"
        forged.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "not trusted"):
            st.import_signed(self.b, forged)
        # An embedded public key is never accepted as authority, even when it verifies.
        doc["signer"]["public_key"] = st.identity(attacker)["public_key"]
        forged.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "embedded keys"):
            st.import_signed(self.b, forged)
        self.assertEqual(self.b.sources(), [])

    def test_forged_signer_claiming_trusted_fingerprint(self):
        out, _, _ = self.export()
        self.pin(self.b, self.a)
        mallory = self.open("mallory")
        key, _ = st._signer(mallory)
        doc = json.loads(out.read_text())
        trusted_fp = doc["signer"]["fingerprint"]
        body = {k: v for k, v in doc["trace"].items() if k != "integrity"}
        doc["signature"]["value"] = base64.b64encode(
            key.sign(st._signed_bytes(trusted_fp, body, traces.digest_of(body)))
        ).decode()
        forged = self.dir / "forged.json"
        forged.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "verification failed"):
            st.import_signed(self.b, forged)
        self.assertEqual(self.b.sources(), [])

    def test_revoked_key_fails_future_imports_and_retrust_restores(self):
        out, _, res = self.export()
        self.pin(self.b, self.a)
        st.import_signed(self.b, out)
        st.untrust(self.b, res["signer_fingerprint_display"])
        later, _, _ = self.export("later.json", purpose="later handoff")
        with self.assertRaisesRegex(ValueError, "revoked"):
            st.import_signed(self.b, later)
        with self.assertRaisesRegex(ValueError, "revoked"):
            st.import_signed(self.b, out)
        self.assertEqual(st.signers(self.b)[0]["active"], False)
        with self.assertRaises(ValueError):
            st.untrust(self.b, res["signer_fingerprint"])
        self.pin(self.b, self.a)
        self.assertTrue(st.import_signed(self.b, later)["verified"])
        with self.assertRaises(ValueError):
            st.untrust(self.b, "0" * 64)

    def test_export_approval_digest_and_no_replace(self):
        pv = st.preview(self.a, [self.ref], "p")
        for bad in ("0" * 64, None, traces.digest_of({"x": 1})):
            with self.assertRaises(ValueError):
                st.export(self.a, [self.ref], "p", bad, self.dir / "x.json")
        with self.assertRaises(ValueError):
            st.export(self.a, [self.ref], "other", pv["digest"], self.dir / "x.json")
        self.assertFalse((self.dir / "x.json").exists())
        out = self.dir / "x.json"
        st.export(self.a, [self.ref], "p", pv["digest"], out)
        first = out.read_bytes()
        with self.assertRaises(FileExistsError):
            st.export(self.a, [self.ref], "p", pv["digest"], out)
        self.assertEqual(out.read_bytes(), first)
        with self.assertRaisesRegex(ValueError, "folder"):
            st.export(self.a, [self.ref], "p", pv["digest"], self.dir / "no" / "x.json")
        self.assertEqual(list(self.dir.glob(".taset-stage-*")), [])

    def test_export_checks_availability_in_transaction(self):
        pv = st.preview(self.a, [self.ref], "p")
        with self.a.tx():
            self.a.db.execute("UPDATE applicability SET expires=1 WHERE span=?", (self.ref,))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            st.export(self.a, [self.ref], "p", pv["digest"], self.dir / "e.json")
        self.assertFalse((self.dir / "e.json").exists())
        # Deleted evidence and edits after preview also block export.
        r = self.a.ingest("n2", [{"locator": "l", "text": "Escalate fraud to risk"}], "n2")
        ref2 = f"{r['source']}.1.1"
        pv2 = st.preview(self.a, [ref2], "p")
        self.a.revise(r["source"], 1, ref=ref2, text="Escalate fraud to legal")
        with self.assertRaises(ValueError):
            st.export(self.a, [ref2], "p", pv2["digest"], self.dir / "e2.json")
        pv3 = st.preview(self.a, [ref2.replace(".1.1", ".2.1")], "p")
        self.a.delete(r["source"])
        with self.assertRaisesRegex(ValueError, "unavailable"):
            st.export(self.a, [ref2.replace(".1.1", ".2.1")], "p", pv3["digest"], self.dir / "e3.json")

    def test_delete_then_import_needs_explicit_reimport_and_dedup(self):
        out, _, _ = self.export()
        self.pin(self.b, self.a)
        first = st.import_signed(self.b, out)
        again = st.import_signed(self.b, out)
        self.assertTrue(again["unchanged"])
        self.assertEqual(len(self.b.sources()), 1)
        self.assertEqual(len(st.received(self.b)), 1)
        self.b.delete(first["source"])
        with self.assertRaisesRegex(ValueError, "deleted"):
            st.import_signed(self.b, out)
        self.assertEqual(self.b.sources(), [])
        back = st.import_signed(self.b, out, reimport_deleted=True)
        self.assertEqual(len(self.b.sources()), 1)
        self.assertEqual(back["trace_digest"], first["trace_digest"])

    def test_paused_workspace_and_failed_import_leave_no_record(self):
        out, _, _ = self.export()
        self.pin(self.b, self.a)
        self.b.setting_set("capture", "off")
        with self.assertRaises(ValueError):
            st.import_signed(self.b, out)
        self.assertEqual(st.received(self.b), [])
        self.assertEqual(self.b.sources(), [])

    def test_cli_register_and_dispatch(self):
        p = argparse.ArgumentParser()
        sub = p.add_subparsers(dest="cmd", required=True)
        st.register(sub)
        run = lambda store, *argv: st.dispatch(store, p.parse_args(["team-trace", *argv]))
        ident = run(self.a, "identity")
        pv = run(self.a, "preview", self.ref, "--purpose", "cli")
        out = self.dir / "cli.json"
        run(self.a, "export", self.ref, "--purpose", "cli", "--digest", pv["digest"], "--output", str(out))
        with self.assertRaises(ValueError):
            run(self.b, "import", str(out))
        run(self.b, "trust", "--name", "Alice", "--public-key", ident["public_key"],
            "--fingerprint", ident["fingerprint_display"])
        self.assertTrue(run(self.b, "import", str(out))["verified"])
        listing = run(self.b, "signers")
        self.assertEqual(listing["signers"][0]["name"], "Alice")
        self.assertEqual(len(listing["received"]), 1)
        run(self.b, "untrust", ident["fingerprint"])
        with self.assertRaisesRegex(ValueError, "revoked"):
            run(self.b, "import", str(out))
        self.b.setting_set("capture", "off")
        with self.assertRaisesRegex(ValueError, "paused"):
            run(self.b, "import", str(out))


if __name__ == "__main__":
    unittest.main()
