"""Точка входа автономного приложения."""

import os
import sys
import traceback
from pathlib import Path


def main() -> None:
    bundle = Path(__file__).parent
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(bundle / "chromium")
    if sys.platform == "win32":
        os.environ["RB_BUNDLED_7ZIP"] = str(bundle / "7zip" / "7z.exe")
        os.environ["RB_BUNDLED_OCR"] = str(bundle / "tesseract" / "tesseract.exe")
    if len(sys.argv) > 2 and sys.argv[1] == "--smoke-test":
        from app.ui.smoke import run_smoke

        raise SystemExit(run_smoke(Path(sys.argv[2])))
    if len(sys.argv) == 1:
        sys.argv.append("--gui")
    from app.main import main as app_main

    app_main()


if __name__ == "__main__":
    try:
        # PyInstaller windowed executables provide no console streams.
        from app.core.config import data_directory

        log = data_directory() / "desktop.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8", buffering=1) as stream:
            sys.stdout = sys.stdout or stream
            sys.stderr = sys.stderr or stream
            main()
    except Exception:
        import ctypes

        with log.open("a", encoding="utf-8") as error_log:
            traceback.print_exc(file=error_log)
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(
                None,
                f"Не удалось запустить RB Tender Monitor. Журнал: {log}",
                "RB Tender Monitor",
                0x10,
            )
        raise SystemExit(1) from None
