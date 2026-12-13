"""Explicit imports only. Reading an agent export never subscribes to its directory."""

import json
import os
import subprocess
import sys
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024


def chunks(text, locator):
    for offset in range(0, len(text), 1200):
        part = text[offset : offset + 1200].strip()
        if part:
            yield {"text": part, "locator": locator, "offset": offset}


def session_text(obj):
    # Claude Code messages and Codex response_item messages only. Tool arguments,
    # reasoning, system messages, and duplicate event_msg mirrors are omitted.
    msg = obj.get("message") if obj.get("type") in ("user", "assistant") else None
    if (
        obj.get("type") == "response_item"
        and isinstance(obj.get("payload"), dict)
        and obj["payload"].get("type") == "message"
    ):
        msg = obj["payload"]
    if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant"):
        return ""
    content = msg.get("content", "")
    if isinstance(content, list):
        content = "\n".join(
            x["text"]
            for x in content
            if isinstance(x, dict)
            and x.get("type") in ("text", "input_text", "output_text")
            and isinstance(x.get("text"), str)
        )
    return (
        f"{msg['role']}: {content}"
        if isinstance(content, str) and content.strip()
        else ""
    )


WINDOWS_IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".tiff")
WINDOWS_OCR_TIMEOUT = 120
WINDOWS_OCR_MAX_OUTPUT = 4 * 1024 * 1024


def macos_media(path):
    from .mac_helpers import command

    if sys.platform != "darwin":
        raise ValueError(
            "local macOS media extraction is unavailable; import a selected transcript"
        )
    result = subprocess.run(
        [*command("extract"), str(path)],
        check=False,
        capture_output=True,
        timeout=300,
    )
    if result.returncode:
        raise ValueError(
            result.stderr.decode(errors="replace")[-600:] or "media extraction failed"
        )
    return json.loads(result.stdout)


def windows_media(path):
    """Local image OCR through Windows.Media.Ocr; audio and video are not supported."""
    if path.suffix.lower() == ".heic":
        raise ValueError(
            "HEIC images are not read by local Windows OCR; export a PNG or JPEG"
        )
    if path.suffix.lower() not in WINDOWS_IMAGE_EXTENSIONS:
        raise ValueError(
            "local audio and video transcription is not available on Windows "
            "(images are read with Windows OCR); import a selected transcript"
        )
    return windows_ocr(path=path)


def windows_ocr(*, path=None, pixels=None):
    if (path is None) == (pixels is None):
        raise ValueError("select one OCR input")
    if pixels is not None and len(pixels) > MAX_BYTES:
        raise ValueError("image exceeds 32 MiB")
    script = Path(__file__).with_name("windows_ocr.ps1")
    # Always the inbox Windows PowerShell 5.1, never a PATH lookup or pwsh.
    shell = (
        Path(os.environ.get("SystemRoot") or r"C:\Windows")
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    if not script.exists() or not shell.exists():
        raise ValueError("Windows OCR is unavailable: PowerShell 5.1 or helper missing")
    try:
        result = subprocess.run(
            [
                str(shell),
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                *(["-Path", str(path)] if path is not None else ["-FromInput"]),
            ],
            check=False,
            capture_output=True,
            **({"stdin": subprocess.DEVNULL} if pixels is None else {"input": pixels}),
            timeout=WINDOWS_OCR_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise ValueError(
            f"Windows OCR timed out after {WINDOWS_OCR_TIMEOUT} seconds"
        ) from None
    if result.returncode:
        raise ValueError(
            result.stderr.decode(errors="replace").strip()[-600:]
            or "Windows OCR failed"
        )
    if len(result.stdout) > WINDOWS_OCR_MAX_OUTPUT:
        raise ValueError("Windows OCR output is too large")
    try:
        data = json.loads(result.stdout.decode("utf-8-sig"))
        if data["kind"] != "image" or not isinstance(data["spans"], list):
            raise ValueError
        for item in data["spans"]:
            if not isinstance(item["text"], str):
                raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ValueError("Windows OCR returned unreadable output") from None
    return data


def read_input(path, kind="auto"):
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.stat().st_size > MAX_BYTES:
        raise ValueError("select a regular file up to 32 MiB")
    ext = path.suffix.lower()
    if kind == "auto":
        if ext in (
            ".png",
            ".jpg",
            ".jpeg",
            ".heic",
            ".tiff",
            ".wav",
            ".aiff",
            ".aif",
            ".m4a",
            ".mp3",
            ".mp4",
            ".mov",
        ):
            kind = "media"
        elif ext in (".csv", ".tsv"):
            kind = "table"
        elif ext == ".eml":
            kind = "email"
        elif ext == ".docx":
            kind = "docx"
        elif ext == ".pdf":
            kind = "pdf"
        elif ext == ".json":
            from .workmap import is_export

            parsed = json.loads(path.read_text(encoding="utf-8-sig"))
            kind = "workmap" if is_export(parsed) else "text"
        elif ext == ".jsonl":
            kind = "session"
        else:
            kind = "text"
    spans = []
    if kind == "workmap":
        from .workmap import read

        spans = read(json.loads(path.read_text(encoding="utf-8-sig")))
    elif kind in ("table", "email", "docx"):
        from . import documents

        spans = {
            "table": documents.table,
            "email": documents.email,
            "docx": documents.word_document,
        }[kind](path)
    elif kind == "media":
        if sys.platform == "win32":
            data = windows_media(path)
        else:
            data = macos_media(path)
        kind = data["kind"]
        for i, item in enumerate(data["spans"], 1):
            for part in chunks(item["text"], f"segment {i}"):
                spans.append(
                    {
                        **part,
                        **{
                            k: item[k]
                            for k in ("start_ms", "end_ms", "bounds")
                            if k in item
                        },
                    }
                )
    elif kind == "pdf":
        from pypdf import PdfReader

        for i, page in enumerate(PdfReader(path).pages, 1):
            spans.extend(chunks(page.extract_text() or "", f"page {i}"))
    else:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        if kind == "session":
            spans = parse_session(lines)
        else:
            for i, line in enumerate(lines, 1):
                spans.extend(chunks(line, f"line {i}"))
    return str(path), kind, spans


def parse_session(lines):
    spans = []
    session_id = None
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        obj = json.loads(line)
        if not isinstance(obj, dict):
            raise ValueError(f"invalid session record on line {i}")
        if obj.get("type") == "session_meta":
            payload = obj.get("payload")
            session_id = payload.get("id") if isinstance(payload, dict) else None
        value = session_text(obj)
        if not value:
            continue
        episode = obj.get("sessionId") or session_id
        metadata = {"role": value.split(":", 1)[0]}
        if isinstance(episode, str) and 0 < len(episode) <= 256:
            metadata["session_id"] = episode
        if isinstance(obj.get("timestamp"), str):
            metadata["recorded_at"] = obj["timestamp"]
        for part in chunks(value, f"line {i}"):
            spans.append({**part, **metadata})
    return spans
