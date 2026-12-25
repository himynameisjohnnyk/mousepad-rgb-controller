"""Builds the portable Windows package: dist/MousePadRGB.zip

The package contains no program file of our own.  It is the official Python
runtime (python.exe / pythonw.exe, digitally signed by the Python Software
Foundation), the Qt libraries (signed by The Qt Company), this app's source
code as plain .py files, and a small .bat file that starts it.  Antivirus
tools that object to unsigned self-extracting programs have nothing to object
to here.

    python tools/make_portable.py --python-dir <folder containing python.exe> [--out dist]

<python-dir> is a Windows Python 3.12 that has requirements.txt installed.
The script itself runs on Windows or Linux.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "MousePadRGB"

# What the app needs from the runtime folder.  Raise it whenever RUNTIME_FILES, the packages or
# the Python version change: the program then tells people to download the whole package again
# instead of updating itself into a runtime that lacks something.
RUNTIME_LEVEL = 1

APP_DIRS = ["data", "firmware"]
RUNTIME_FILES = ["python.exe", "pythonw.exe", "python3.dll", "python312.dll",
                 "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"]
STDLIB_SKIP = {"site-packages", "test", "tkinter", "idlelib", "turtledemo", "ensurepip",
               "lib2to3", "venv", "pydoc_data", "__pycache__", "__phello__"}
DLLS_SKIP = {"_msi.pyd", "_sqlite3.pyd", "sqlite3.dll", "winsound.pyd"}
PYSIDE_FILES = ["__init__.py", "_config.py", "_git_pyside_version.py", "pyside6.abi3.dll",
                "QtCore.pyd", "QtGui.pyd", "QtWidgets.pyd", "QtNetwork.pyd",
                "Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "Qt6Network.dll",
                "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "concrt140.dll",
                "vcruntime140.dll", "vcruntime140_1.dll"]
PYSIDE_PLUGINS = ["platforms/qwindows.dll", "styles/qmodernwindowsstyle.dll",
                  "imageformats/qico.dll", "imageformats/qgif.dll", "imageformats/qjpeg.dll"]
PACKAGES = ["shiboken6", "usb", "serial", "libusb_package", "importlib_resources"]
PACKAGE_SKIP_SUFFIXES = (".lib", ".pyi", ".pyc")
PACKAGE_SKIP_DIRS = {"__pycache__", "__pyinstaller"}

LAUNCHER = """@echo off
rem Starts Mouse Pad RGB Controller.  Nothing is installed: delete this folder to remove it.
if not exist "%~dp0runtime\\pythonw.exe" (
  echo.
  echo  This program has to be unzipped before it can start.
  echo.
  echo  Close this window, right-click the downloaded MousePadRGB zip file,
  echo  choose "Extract All", then open the new folder and start it from there.
  echo.
  pause
  exit /b 1
)
start "" "%~dp0runtime\\pythonw.exe" "%~dp0app\\main.py" %*
"""

# Makes the runtime ignore any other Python on the computer (registry, environment variables).
PTH = "Lib\nDLLs\nLib\\site-packages\n..\\app\n"


def copy_tree(src: Path, dst: Path, skip_dirs=frozenset(), skip_suffixes=()) -> None:
    for path in src.rglob("*"):
        rel = path.relative_to(src)
        if any(part in skip_dirs for part in rel.parts) or path.is_dir():
            continue
        if path.name.endswith(skip_suffixes):
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def write_update(app: Path, out_dir: Path) -> tuple[Path, Path]:
    """The in-app update: the `app` folder alone, plus the small file that announces it."""
    version = re.search(r'^VERSION = "([^"]+)"', (app / "settings.py").read_text(encoding="utf-8"),
                        re.M).group(1)
    for stale in list(out_dir.glob("app-*.zip")):
        stale.unlink()
    archive = out_dir / f"app-{version}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(app.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                z.write(path, path.relative_to(app).as_posix())
    data = archive.read_bytes()
    latest = out_dir / "latest.json"
    latest.write_text(json.dumps({"version": version, "file": archive.name,
                                  "sha256": hashlib.sha256(data).hexdigest(), "size": len(data),
                                  "needs_runtime": RUNTIME_LEVEL}, indent=2) + "\n", encoding="utf-8")
    return archive, latest


def build(python_dir: Path, out_dir: Path) -> Path:
    site = python_dir / "Lib" / "site-packages"
    for needed in [python_dir / "pythonw.exe", site / "PySide6" / "QtWidgets.pyd"]:
        if not needed.exists():
            sys.exit(f"Missing {needed}: point --python-dir at a Windows Python with the "
                     "requirements installed.")
    package = out_dir / NAME
    if package.exists():
        shutil.rmtree(package)
    runtime, app = package / "runtime", package / "app"
    runtime.mkdir(parents=True)
    app.mkdir()

    for name in RUNTIME_FILES:
        shutil.copy2(python_dir / name, runtime / name)
    (runtime / "python312._pth").write_text(PTH, encoding="ascii")
    (runtime / "level.txt").write_text(f"{RUNTIME_LEVEL}\n", encoding="ascii")
    for item in (python_dir / "DLLs").iterdir():
        if item.is_file() and item.name not in DLLS_SKIP:
            (runtime / "DLLs").mkdir(exist_ok=True)
            shutil.copy2(item, runtime / "DLLs" / item.name)
    copy_tree(python_dir / "Lib", runtime / "Lib", STDLIB_SKIP, (".pyc",))

    target_site = runtime / "Lib" / "site-packages"
    for name in PYSIDE_FILES:
        (target_site / "PySide6").mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / "PySide6" / name, target_site / "PySide6" / name)
    for name in PYSIDE_PLUGINS:
        target = target_site / "PySide6" / "plugins" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(site / "PySide6" / "plugins" / name, target)
    for name in PACKAGES:
        copy_tree(site / name, target_site / name, PACKAGE_SKIP_DIRS, PACKAGE_SKIP_SUFFIXES)
    for pyd in site.glob("hid*.pyd"):
        shutil.copy2(pyd, target_site / pyd.name)

    for source in sorted(ROOT.glob("*.py")):
        shutil.copy2(source, app / source.name)
    for name in APP_DIRS:
        copy_tree(ROOT / name, app / name, {"__pycache__"})
    (package / "Start Mouse Pad RGB.bat").write_text(LAUNCHER, encoding="ascii", newline="\r\n")
    write_update(app, out_dir)

    archive = out_dir / f"{NAME}.zip"
    if archive.exists():
        archive.unlink()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path in sorted(package.rglob("*")):
            if path.is_file():
                z.write(path, Path(NAME) / path.relative_to(package))
    return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--python-dir", required=True, type=Path)
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    result = build(args.python_dir.resolve(), args.out.resolve())
    print(f"wrote {result} ({result.stat().st_size / 1e6:.1f} MB)")
