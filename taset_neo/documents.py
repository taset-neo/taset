"""Read selected document formats without following links or executing attachments."""

import csv
import re
import zipfile
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

from .inputs import chunks
from .privacy import scrub


def table(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = csv.reader(
            f, delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True
        )
        labels = next(rows, [])
        if not labels or len(labels) > 256:
            raise ValueError("table needs a header with 1–256 columns")
        spans = []
        for n, row in enumerate(rows, 2):
            cells = []
            for index, value in enumerate(row):
                if not value.strip():
                    continue
                label = labels[index].strip() if index < len(labels) else ""
                label = label or f"Column {index + 1}"
                if re.search(
                    r"(?i)(password|secret|api.?key|access.?token|private.?key|authorization)",
                    label,
                ):
                    value = "[credential removed]"
                cells.append(f"{label}: {value}")
            spans.extend(chunks(" · ".join(cells), f"row {n}"))
        return spans


def email(path):
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    spans = []
    timestamp = None
    if msg["Date"]:
        try:
            dt = parsedate_to_datetime(str(msg["Date"]))
            if dt.tzinfo:
                timestamp = dt.isoformat()
        except (ValueError, TypeError, OverflowError):
            pass
    for field in ("Subject", "From", "To", "Date"):
        if msg[field]:
            spans.extend(chunks(f"{field}: {msg[field]}", field))
    body = msg.get_body(preferencelist=("plain",))
    if body and body.get_content_type() == "text/plain" and not body.is_attachment():
        spans.extend(chunks(body.get_content(), "message body"))
    if timestamp:
        for span in spans:
            span["recorded_at"] = timestamp
    return spans


def word_document(path):
    try:
        with zipfile.ZipFile(path) as z:
            info = z.getinfo("word/document.xml")
            if info.file_size > 16 * 1024 * 1024:
                raise ValueError("document XML exceeds 16 MiB")
            xml = z.read(info)
        if b"<!DOCTYPE" in xml.upper() or b"<!ENTITY" in xml.upper():
            raise ValueError("unsupported document XML declarations")
        root = ET.fromstring(xml)
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError("invalid DOCX document") from exc
    spans = []
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for i, para in enumerate(root.iter(ns + "p"), 1):
        content = "".join(x.text or "" for x in para.iter(ns + "t"))
        spans.extend(chunks(scrub(content), f"paragraph {i}"))
    return spans
