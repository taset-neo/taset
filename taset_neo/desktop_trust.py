"""Privacy and access report with the agent activity log, for owners and administrators."""
from datetime import datetime

from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFileDialog, QTextBrowser, QVBoxLayout

from . import audit, trust
from .desktop import heading, text_label
from .store import Store


def render(home, workspace):
    store = Store(home, workspace)
    try:
        text = trust.markdown(trust.report(store))
        rows = audit.entries(store, limit=30)
    finally:
        store.db.close()
    lines = ["## Recent agent activity", ""]
    if not rows:
        lines.append("No agent has read this workspace yet.")
    for row in rows:
        when = datetime.fromtimestamp(row["at"]).strftime("%b %d %H:%M")
        asked = row["request"].get("query") or ", ".join(row["request"].get("queries", [])) or row["request"].get("citation", "")
        got = ", ".join(row["sources"]) or row["outcome"]
        lines.append(f"- {when} · **{row['client']}** · {row['tool']}" + (f" “{asked}”" if asked else "") + f" → {got}")
    return text + "\n" + "\n".join(lines) + "\n"


class TrustDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self.w = window
        self.setWindowTitle("Privacy and access")
        self.setMinimumSize(720, 640)
        layout = QVBoxLayout(self)
        layout.addWidget(heading("Privacy and access", 1))
        layout.addWidget(text_label("Measured from this workspace now: where data is stored, what agents may read, "
                                    "what they did read, and any organization policy."))
        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(False)
        self.view.setAccessibleName("Privacy and access report")
        layout.addWidget(self.view, 1)
        buttons = QDialogButtonBox()
        buttons.addButton("Refresh", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.refresh)
        buttons.addButton("Copy report", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.copy)
        buttons.addButton("Save report…", QDialogButtonBox.ButtonRole.ActionRole).clicked.connect(self.save)
        buttons.addButton(QDialogButtonBox.StandardButton.Close).clicked.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self):
        try:
            self.text = render(self.w.home, self.w.workspace)
        except Exception as error:  # show the problem instead of an empty window
            self.text = f"The report could not be built: {error}"
        self.view.setMarkdown(self.text)

    def copy(self):
        QGuiApplication.clipboard().setText(self.text)
        self.w.say("Report copied.")

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save report", "taset-privacy-report.md", "Markdown (*.md)")
        if path:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self.text)
            self.w.say("Report saved.")
