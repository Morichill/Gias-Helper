from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata
from PyInstaller.utils.hooks.qt import pyside6_library_info

root = Path(SPECPATH).parent
assets = Path(os.environ["RB_BUILD_ASSETS"])
qt_plugins = pyside6_library_info.collect_plugins("platforms")
datas = [
    (str(root / "app/database/migrations"), "app/database/migrations"),
    (str(assets / "NOTICE.txt"), "."),
]
datas += collect_data_files("alembic")
for distribution in ("APScheduler", "keyring", "icalendar", "tzlocal"):
    datas += copy_metadata(distribution)
hiddenimports = [
    "sqlalchemy.dialects.sqlite.aiosqlite", "sqlalchemy.dialects.sqlite.pysqlite",
    "aiosqlite", "asyncio",
    "apscheduler.schedulers.asyncio", "apscheduler.executors.asyncio",
    "apscheduler.jobstores.memory", "apscheduler.triggers.interval", "apscheduler.triggers.cron",
]
hiddenimports += collect_submodules("alembic")
hiddenimports += [
    "keyring.backends.Windows" if sys.platform == "win32" else "keyring.backends.SecretService"
]
a = Analysis(
    [str(root / "build_scripts/entry.py")],
    pathex=[str(root)],
    binaries=qt_plugins,
    datas=datas,
    hiddenimports=hiddenimports,
    # python-docx opens templates through ../templates, so docx/parts must exist on disk.
    module_collection_mode={"docx.parts": "pyc"},
    excludes=["numpy", "PyQt5", "PyQt6", "tkinter", "IPython"],
)
exe = EXE(
    PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="RBTenderMonitor",
    console=False, upx=False,
)
# Helper executables carry private DLLs. Keep them out of dependency analysis.
helpers = []
for name in (("chromium", "7zip", "tesseract") if sys.platform == "win32" else ("chromium",)):
    helpers += Tree(str(assets / name), prefix=name, excludes=[".links", "INSTALLATION_COMPLETE"])
app = COLLECT(exe, a.binaries, a.datas, helpers, strip=False, upx=False, name="RBTenderMonitor")
