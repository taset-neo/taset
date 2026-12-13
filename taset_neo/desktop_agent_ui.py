"""Agent marks, rows and the Connect flow shared by Chat and Connections."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from PySide6.QtCore import QByteArray, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMessageBox, QProgressDialog, QVBoxLayout, QWidget

from . import acp, agent_catalog

_ICONS: dict = {}
_ROWS = {"at": 0.0, "rows": None, "home": None}


def _ui():
    from . import desktop
    return desktop


def agents(home, force=False):
    """Every known agent with what was found on this Mac (cached for 20 seconds)."""
    key = (home, tuple(e["id"] for e in acp.CATALOG))
    if force or _ROWS["rows"] is None or _ROWS["home"] != key or time.monotonic() - _ROWS["at"] > 20:
        _, rows = acp.catalog(home=home)
        _ROWS.update(at=time.monotonic(), rows=rows, home=key)
    return _ROWS["rows"]


def forget_cache():
    _ROWS["rows"] = None


def pixmap(agent_id, size=20, color=None):
    """The agent's official mark, tinted with its brand colour, on a soft rounded tile."""
    d = _ui()
    ink = color or (agent_catalog.BY_ID.get(agent_id) or {}).get("color") or d.THEME["ink"]
    key = (agent_id, size, ink, d.THEME["chip"])
    if key in _ICONS:
        return _ICONS[key]
    ratio = 2.0
    pm = QPixmap(int(size * ratio), int(size * ratio))
    pm.setDevicePixelRatio(ratio)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = agent_catalog.logo_path(agent_id)
    if path:
        svg = Path(path).read_text(encoding="utf-8").replace("currentColor", ink)
        renderer = QSvgRenderer(QByteArray(svg.encode()))
        pad = 0 if agent_id == "hermes" else size * 0.16
        if pad:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(d.THEME["chip"]))
            p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.24, size * 0.24)
        renderer.render(p, QRectF(pad, pad, size - 2 * pad, size - 2 * pad))
    else:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(d.THEME["chip"]))
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.24, size * 0.24)
        p.setPen(QColor(d.THEME["ink_soft"]))
        p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, "•")
    p.end()
    _ICONS[key] = pm
    return pm


def icon(agent_id, size=20):
    return QIcon(pixmap(agent_id, size))


def mark(agent_id, size=28):
    label = QLabel()
    label.setPixmap(pixmap(agent_id, size))
    label.setFixedSize(QSize(size, size))
    label.setAccessibleName("logo")
    return label


def describe(row):
    """One line on what was found and how it will start."""
    seen = ("Found: " + ", ".join(row["evidence"]) + ". ") if row.get("evidence") else ""
    how = {"installed": "Starts with its own command.",
           "npx": "Starts its official connector through Node.js.",
           "downloaded": "Starts the connector you downloaded.",
           "download": "Needs a one-time download of " + (row.get("vendor") or "the vendor") + "'s connector."}
    return seen + (how.get(row.get("method")) or ("Needs " + ", ".join(row.get("missing") or ["setup"]) + "."))


class _Done(QObject):
    finished = Signal(object, object)


def connect(window, row, after=None):
    """Connect one agent: confirm a download when one is needed, then remember the choice."""
    home = window.home
    if row["method"] == "download":
        dl = row["download"]
        box = QMessageBox(window)
        box.setWindowTitle(f"Connect {row['name']}")
        box.setText(f"Download {row['vendor']}'s official connector for {row['name']}?")
        box.setInformativeText(
            f"Taset will fetch version {dl['version']} from\n{dl['url']}\n\n"
            "It is checked against the checksum published in the Agent Client Protocol registry before "
            "anything is unpacked, and kept in Taset's own folder. It runs only when you chat with "
            f"{row['name']}, under your own {row['vendor']} sign-in.")
        box.setStandardButtons(QMessageBox.StandardButton.Cancel)
        go = box.addButton("Download and connect", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is not go:
            return False
        progress = QProgressDialog(f"Downloading {row['name']} connector…", "Cancel", 0, 0, window)
        progress.setWindowTitle("Connecting")
        progress.setMinimumDuration(0)
        progress.setValue(0)
        done = _Done(window)
        state = {"bytes": 0, "size": 0}

        def work():
            try:
                agent_catalog.install(home, row["id"], dl,
                                      progress=lambda n, size: state.update(bytes=n, size=size))
                done.finished.emit(True, None)
            except Exception as exc:  # shown to the person
                done.finished.emit(False, exc)

        timer = QTimer(progress)
        timer.setInterval(150)

        def tick():
            if state["size"]:
                progress.setMaximum(100)
                progress.setValue(int(100 * state["bytes"] / state["size"]))
                progress.setLabelText(f"Downloading {row['name']} connector… "
                                      f"{state['bytes'] // (1 << 20)} of {state['size'] // (1 << 20)} MB")
        timer.timeout.connect(tick)
        timer.start()

        def finished(ok, error):
            timer.stop()
            progress.close()
            if ok:
                agent_catalog.set_connected(home, row["id"])
                forget_cache()
                if after:
                    after(row["id"])
            else:
                QMessageBox.warning(window, f"Connect {row['name']}", f"{row['name']} was not connected: {error}")

        done.finished.connect(finished)
        threading.Thread(target=work, daemon=True).start()
        return True
    if not row.get("command"):
        QMessageBox.information(window, f"Connect {row['name']}",
                                f"{row['name']} cannot start on this Mac yet: needs "
                                f"{', '.join(row.get('missing') or ['setup'])}." +
                                (f"\n\nGet it from {row['website']}" if row.get("website") else ""))
        return False
    agent_catalog.set_connected(home, row["id"])
    forget_cache()
    if after:
        after(row["id"])
    return True


def disconnect(window, row, after=None):
    agent_catalog.set_connected(window.home, row["id"], False)
    forget_cache()
    if after:
        after(row["id"])


def agent_row(window, row, buttons):
    """Logo, name, vendor, what was found, and the given buttons."""
    d = _ui()
    holder = QWidget()
    h = QHBoxLayout(holder)
    h.setContentsMargins(0, 10, 0, 10)
    h.setSpacing(14)
    h.addWidget(mark(row["id"], 30), 0, Qt.AlignmentFlag.AlignTop)
    col = QVBoxLayout()
    col.setSpacing(2)
    title = QHBoxLayout()
    title.setSpacing(8)
    title.addWidget(d.heading(row["name"], 3))
    if row.get("vendor"):
        title.addWidget(d.text_label(row["vendor"], "Meta", 0.85, wrap=False))
    if row.get("connected"):
        title.addWidget(d.chip("Connected", "accent"))
    title.addStretch(1)
    col.addLayout(title)
    body = d.text_label(describe(row), "Body", 0.92)
    body.setToolTip(row.get("about", ""))
    col.addWidget(body)
    h.addLayout(col, 1)
    bar = QHBoxLayout()
    bar.setSpacing(8)
    for text, role, slot in buttons:
        bar.addWidget(d.button(text, role, slot))
    h.addLayout(bar)
    return holder
