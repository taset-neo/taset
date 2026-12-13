"""Play a bounded excerpt from its original meeting track, on this device."""
import math
from pathlib import Path
import sys
import tempfile
import wave

from .meeting import original_folder


def write_excerpt(store, citation, target):
    evidence = store.evidence(citation)
    channel = evidence.get("channel")
    start = evidence.get("start_ms")
    if channel not in ("system", "microphone") or not isinstance(start, int) or start < 0:
        raise ValueError("This citation has no audio position.")
    folder = original_folder(store, citation)
    track = folder / (channel + ".wav")
    if track.is_symlink() or not track.is_file():
        raise ValueError("The original audio track is missing.")
    with wave.open(str(track), "rb") as audio:
        rate = audio.getframerate()
        begin = start * rate // 1000
        end = evidence.get("end_ms")
        limit = min(end, start + 30000) if isinstance(end, int) and end > start else start + 10000
        last = min(audio.getnframes(), math.ceil(limit * rate / 1000))
        if last <= begin:
            raise ValueError("The original track ends before this excerpt.")
        audio.setpos(begin)
        with wave.open(str(target), "wb") as clip:
            clip.setparams(audio.getparams())
            while begin < last:
                data = audio.readframes(min(8192, last - begin))
                if not data:
                    raise ValueError("The original audio track is incomplete.")
                clip.writeframesraw(data)
                begin += len(data) // (audio.getnchannels() * audio.getsampwidth())
        return (last * 1000 // rate - start, channel)


def play(parent, store, citation):
    from PySide6.QtCore import QProcess, QTimer
    from PySide6.QtWidgets import QDialog, QLabel, QPushButton, QVBoxLayout

    with tempfile.TemporaryDirectory(prefix="taset-audio-") as temp:
        path = Path(temp) / "excerpt.wav"
        duration, channel = write_excerpt(store, citation, path)
        dialog = QDialog(parent)
        dialog.setWindowTitle("Original meeting audio")
        layout = QVBoxLayout(dialog)
        label = QLabel(f"{channel.capitalize()} · {duration / 1000:.1f} seconds")
        layout.addWidget(label)
        close = QPushButton("Stop and close")
        close.clicked.connect(dialog.reject)
        layout.addWidget(close)
        if sys.platform == "darwin":
            player = QProcess(dialog)
            player.start("/usr/bin/afplay", [str(path)])
            if not player.waitForStarted(2000):
                raise ValueError("The Mac audio player could not start.")
            player.finished.connect(dialog.accept)
            try:
                completed = dialog.exec() == QDialog.DialogCode.Accepted
                if completed and player.exitCode() != 0:
                    raise ValueError("The original excerpt could not be played on the current audio output.")
            finally:
                if player.state() != QProcess.ProcessState.NotRunning:
                    player.kill()
                    player.waitForFinished(2000)
        elif sys.platform == "win32":
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
            timer = QTimer(dialog)
            timer.setSingleShot(True)
            timer.timeout.connect(dialog.accept)
            timer.start(duration + 250)
            try:
                dialog.exec()
            finally:
                winsound.PlaySound(None, 0)
