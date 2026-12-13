"""Owner-controlled handoff of a selected set of workspace observations."""
import json
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QFileDialog, QLabel, QLineEdit,
                               QPlainTextEdit, QPushButton, QVBoxLayout)
from . import decisions, signed_traces, traces


def install(window):
    menu = window.menuBar().addMenu("Traces")

    def share():
        dialog = QDialog(window)
        dialog.setWindowTitle("Share selected evidence")
        dialog.resize(565, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("What is this trace for?"))
        purpose = QLineEdit()
        layout.addWidget(purpose)
        layout.addWidget(QLabel("Paste citation IDs from Search, one per line."))
        refs = QPlainTextEdit()
        layout.addWidget(refs)
        signed = QCheckBox("Sign with this workspace’s team key")
        layout.addWidget(signed)
        preview = QPushButton("Preview exact contents")
        layout.addWidget(preview)
        contents = QPlainTextEdit()
        contents.setReadOnly(True)
        layout.addWidget(contents)
        write = QPushButton("Approve and save a trace file…")
        write.setEnabled(False)
        layout.addWidget(write)
        digest = None

        def clear():
            nonlocal digest
            digest = None
            write.setEnabled(False)
            contents.clear()

        def show():
            nonlocal digest
            clear()
            transport = signed_traces if signed.isChecked() else traces
            ok, packet = window.attempt(lambda: transport.preview(window.store, refs.toPlainText().split(), purpose.text()))
            if ok:
                digest = packet["digest"]
                contents.setPlainText(json.dumps(packet["payload"], indent=2, ensure_ascii=False))
                write.setEnabled(True)

        def save():
            target, _ = QFileDialog.getSaveFileName(dialog, "Save approved trace", "trace.json", "Trace (*.json)")
            if target:
                transport = signed_traces if signed.isChecked() else traces
                ok, _ = window.attempt(lambda: transport.export(window.store, refs.toPlainText().split(), purpose.text(), digest, target))
                if ok:
                    dialog.accept()
                    window.say("Trace saved. Share this file with the intended recipient.")

        signed.toggled.connect(clear)
        refs.textChanged.connect(clear)
        purpose.textChanged.connect(clear)
        preview.clicked.connect(show)
        write.clicked.connect(save)
        dialog.exec()

    def manage_signers():
        dialog = QDialog(window)
        dialog.setWindowTitle("Manage team signers")
        dialog.resize(580, 550)
        layout = QVBoxLayout(dialog)
        identity = signed_traces.identity(window.store)
        layout.addWidget(QLabel("Your workspace public key and fingerprint"))
        keys = QPlainTextEdit()
        keys.setReadOnly(True)
        keys.setPlainText(identity["public_key"] + "\n" + identity["fingerprint_display"])
        layout.addWidget(keys)
        layout.addWidget(QLabel("Confirm a teammate’s fingerprint through a separate channel."))
        fields = []
        for title in ("Teammate name", "Public key", "Verified fingerprint"):
            field = QLineEdit()
            field.setPlaceholderText(title)
            field.setAccessibleName(title)
            fields.append(field)
            layout.addWidget(field)
        save = QPushButton("Trust this key")
        layout.addWidget(save)
        signers = QComboBox()
        remove = QPushButton("Revoke selected key")
        layout.addWidget(signers)
        layout.addWidget(remove)
        status = QLabel()
        status.setWordWrap(True)
        layout.addWidget(status)
        def refresh():
            signers.clear()
            for signer in signed_traces.signers(window.store):
                if signer["active"]:
                    signers.addItem(signer["name"] + " · " + signer["fingerprint"][:12], signer["fingerprint"])
            remove.setEnabled(signers.count() > 0)
        def change(fn):
            try:
                fn()
                refresh()
                status.setText("Trusted signers updated.")
            except ValueError as exc:
                status.setText(str(exc))
        save.clicked.connect(lambda: change(lambda: signed_traces.trust(window.store, *(f.text() for f in fields))))
        remove.clicked.connect(lambda: change(lambda: signed_traces.untrust(window.store, signers.currentData())))
        refresh()
        dialog.exec()

    def receive(signed=False):
        path, _ = QFileDialog.getOpenFileName(window, "Import trace as private observations", "", "Trace (*.json)")
        if path:
            importer = signed_traces.import_signed if signed else traces.import_trace
            ok, receipt = window.attempt(lambda: importer(window.store, path))
            if ok:
                window.refresh()
                window.go("sources")
                window.say(f"Verified signature from {receipt['issuer']}. Evidence is available in Sources." if signed
                           else "Imported shared observations into this workspace.")

    def review():
        dialog = QDialog(window)
        dialog.setWindowTitle("Learn a decision from examples")
        dialog.resize(500, 470)
        layout = QVBoxLayout(dialog)
        fields = []
        for name in ("Task name", "Citation from Search", "Outcome you approved"):
            layout.addWidget(QLabel(name))
            field = QLineEdit()
            field.setAccessibleName(name)
            layout.addWidget(field)
            fields.append(field)
        task, ref, outcome = fields
        split = QComboBox()
        split.addItem("Use this example to learn", "training")
        split.addItem("Reserve this source for testing", "held-out")
        layout.addWidget(split)
        save = QPushButton("Save reviewed example")
        evaluate = QPushButton("Test this task on reserved examples")
        report = QPlainTextEdit()
        report.setReadOnly(True)
        for widget in (save, evaluate, report):
            layout.addWidget(widget)

        def show_result(call):
            try:
                result = call()
                report.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            except ValueError as error:
                report.setPlainText(str(error))
        save.clicked.connect(lambda: show_result(lambda: decisions.label(
            window.store, task.text(), ref.text().strip(), outcome.text(), split.currentData())))
        evaluate.clicked.connect(lambda: show_result(lambda: decisions.evaluate(window.store, task.text())))
        dialog.exec()

    menu.addAction("Manage team signers…", manage_signers)
    menu.addAction("Review decision examples…", review)
    menu.addAction("Share selected evidence…", share)
    menu.addAction("Import an unsigned trace…", lambda: receive(False))
    menu.addAction("Verify and import a signed trace…", lambda: receive(True))
