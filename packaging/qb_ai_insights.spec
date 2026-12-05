# PyInstaller recipe for the Windows program. Built by build_installer.bat:
#   pyinstaller --noconfirm --clean packaging\qb_ai_insights.spec
# Produces dist\QB AI Insights\QB AI Insights.exe (a folder build: starts fast
# and is less likely to upset antivirus tools than a single-file build).
import os
from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))

hidden = (collect_submodules("uvicorn") + collect_submodules("app")
          + ["h11", "anyio._backends._asyncio", "dotenv", "defusedxml.ElementTree"])

a = Analysis(
    [os.path.join(ROOT, "packaging", "launcher.py")],
    pathex=[ROOT],
    datas=[(os.path.join(ROOT, "app", "web"), os.path.join("app", "web"))],
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "playwright"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="QB AI Insights",
    console=False,          # no black window; the app is used from the browser
    icon=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="QB AI Insights")
