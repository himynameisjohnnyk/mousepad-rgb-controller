# PyInstaller build description:  python -m PyInstaller --noconfirm MousePadRGB.spec
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

# Parts of Qt this app never uses; leaving them out keeps the .exe small.
UNWANTED = ("opengl32sw", "qt6quick", "qt6qml", "qt6pdf", "qt6virtualkeyboard", "qt6opengl",
            "qt6svg", "d3dcompiler", "qtvirtualkeyboard", "qpdf", "qsvg", "qtuiotouch",
            "qoffscreen", "qminimal", "qdirect2d", "qt6dbus")


def wanted(entry):
    return not any(word in entry[0].replace("\\", "/").lower() for word in UNWANTED)


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=collect_dynamic_libs("libusb_package"),
    datas=[("data/devices.json", "data"),
           ("firmware/pico_circuitpython/code.py", "firmware/pico_circuitpython"),
           *collect_data_files("libusb_package")],
    hiddenimports=["usb.backend.libusb1", "serial.tools.list_ports_windows"],
    excludes=["tkinter", "unittest", "pydoc", "PySide6.QtQml", "PySide6.QtQuick",
              "PySide6.QtOpenGL", "PySide6.QtSvg", "PySide6.QtPdf", "PIL", "pytest"],
    noarchive=False,
)
a.binaries = [b for b in a.binaries if wanted(b)]
a.datas = [d for d in a.datas if wanted(d) and "/translations/" not in d[0].replace("\\", "/")]
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="MousePadRGB",
    icon="assets/app.ico",
    version="version_info.txt",
    console=False,                 # a normal windowed program, no black console window
    upx=False,
    runtime_tmpdir=None,
)
