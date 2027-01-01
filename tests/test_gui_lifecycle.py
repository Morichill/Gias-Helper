"""Проверка фактического завершения цикла событий рабочего окна."""

import os
import subprocess
import sys
import unittest
from pathlib import Path


class GuiLifecycleTests(unittest.TestCase):
    def check_exit(self, position: str) -> None:
        script = """
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from app.ui.window import Window, configure_app

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

app = QApplication([])
configure_app(app)
with TemporaryDirectory() as work:
    window = Window(Path(work), start_worker=False)
    window.show()
    window.tray.hide()
    if sys.argv[1] == "startup":
        QTimer.singleShot(0, window.close)
    else:
        window.worker.ready.connect(lambda: QTimer.singleShot(0, window.close))
    window.worker.start()
    QTimer.singleShot(15000, lambda: app.exit(92))
    status = app.exec()
    if window.worker.isRunning():
        window.worker.shutdown()
        window.worker.wait(8000)
    raise SystemExit(status)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, position],
            cwd=Path(__file__).resolve().parents[1],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            # The child has a separate 15-second Qt watchdog once the event loop starts.
            timeout=90,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, f"{result.stdout}\n{result.stderr}")

    def test_close_event_finishes_desktop_process(self) -> None:
        self.check_exit("after-startup")

    def test_close_during_startup_waits_for_worker(self) -> None:
        self.check_exit("startup")
