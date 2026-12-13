"""Mac packaged meeting indexing with generated speech. No recording permissions needed."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def run(cli):
    with tempfile.TemporaryDirectory(prefix="taset-meeting-check-") as temp:
        root = Path(temp)
        at = "2026-11-25T10:30:00Z"
        (root / "session.json").write_text(json.dumps({
            "format": 1, "id": "synthetic-meeting", "app": "Test meeting"}))
        (root / "events.jsonl").write_text("\n".join(json.dumps(event) for event in [
            {"type": "screen", "text": "Orchard planning board", "captured_at": at},
            {"type": "finished", "started_at": at, "tracks": {
                "system": {"samples": 32000, "offset_ms": 500},
                "microphone": {"samples": 32000, "offset_ms": 1500}}}]))
        tracks = {"microphone": ("The lighthouse is on the coast.", "lighthouse"),
                  "system": ("There are elephants in the garden.", "elephants")}
        for name, (line, _) in tracks.items():
            aiff = root / (name + ".aiff")
            subprocess.run(["/usr/bin/say", "-o", str(aiff), line], check=True)
            subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@16000",
                            str(aiff), str(root / (name + ".wav"))], check=True)
        def call(*args):
            env = os.environ.copy()
            env.pop("TASET_WHISPER_MODEL", None)
            return json.loads(subprocess.check_output([str(cli), "--home", str(root / "home"), *args],
                                                      timeout=650, env=env))
        result = call("meeting", "index", str(root))
        assert not result["warnings"], result["warnings"]
        for channel, query in [("screen", "orchard"), *((k, v[1]) for k, v in tracks.items())]:
            hits = call("context", query)["items"]
            assert hits and hits[0]["channel"] == channel, (channel, hits)
            evidence = call("evidence", hits[0]["citation"])
            assert query in evidence["text"].lower(), (query, evidence)
            print(channel, evidence["text"].strip(), hits[0]["captured_at"])
        assert call("meeting", "index", str(root))["sources"] == result["sources"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cli", type=Path)
    run(parser.parse_args().cli.resolve())
