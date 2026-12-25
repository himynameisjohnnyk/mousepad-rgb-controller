"""Mouse Pad RGB Controller: program entry point.

    main.py                 open the app
    main.py --minimized     start in the notification area (used by "Start with Windows")
    main.py --selftest DIR  open every screen against the real hardware scan of this
                            computer, save pictures and a summary into DIR, then exit
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import platform
import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

import settings as app_settings
import updater
from settings import APP_ID, APP_NAME, ORG, VERSION

log = logging.getLogger("mprgb.main")
LEGACY_INSTANCE_NAME = "MousePadRGB-single-instance"     # version 0.1.0
INSTANCE_NAME = "MousePadRGB-instance-2"


def another_instance_running() -> bool:
    """True when the same version is already open (it is asked to come to the front).

    A copy of a different version makes room instead: it closes itself, and this
    one carries on starting.
    """
    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_NAME)
    if not socket.waitForConnected(300):
        return False
    socket.write(f"hello {VERSION}\n".encode("ascii"))
    socket.waitForBytesWritten(500)
    reply = b""
    deadline = time.monotonic() + 2.0
    while b"\n" not in reply and time.monotonic() < deadline:
        if socket.waitForReadyRead(200):
            reply += bytes(socket.readAll())
        elif socket.state() != QLocalSocket.LocalSocketState.ConnectedState:
            break
    socket.disconnectFromServer()
    if reply.strip() != b"closing":
        return True
    log.info("A copy of another version was open; it is closing to make room for this one.")
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:                 # wait for it to be gone
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE_NAME)
        if not probe.waitForConnected(200):
            return False
        probe.disconnectFromServer()
        time.sleep(0.2)
    return True


def listen_for_other_instances(window) -> QLocalServer:
    QLocalServer.removeServer(INSTANCE_NAME)       # clears a stale name after a crash
    server = QLocalServer(window)

    def on_connection() -> None:
        connection = server.nextPendingConnection()
        if connection is None:
            return
        connection.waitForReadyRead(500)
        message = bytes(connection.readAll()).decode("ascii", "replace").strip()
        if message.startswith("hello ") and message != f"hello {VERSION}":
            connection.write(b"closing\n")
            connection.waitForBytesWritten(500)
            connection.disconnectFromServer()
            log.info("Version %s was started; closing this copy (%s).", message[6:], VERSION)
            server.close()
            QTimer.singleShot(0, window.quit)
            return
        connection.write(b"here\n")
        connection.waitForBytesWritten(500)
        connection.disconnectFromServer()
        window.show_from_tray()

    server.newConnection.connect(on_connection)
    if not server.listen(INSTANCE_NAME):
        log.warning("Single-instance check unavailable: %s", server.errorString())
    return server


def close_legacy_copy() -> bool:
    """End a still-running copy of version 0.1.0, which cannot be asked to close.

    That version keeps running in the notification area after its window is closed,
    and when another copy starts it only brings its own window forward, so without
    this the old version is what would open.  The process is found through the
    program's own named pipe and checked by file name before it is ended.
    """
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    invalid = wintypes.HANDLE(-1).value
    generic_read, open_existing = 0x80000000, 3
    terminate, synchronize, query_limited = 0x0001, 0x00100000, 0x1000

    pipe = k32.CreateFileW("\\\\.\\pipe\\" + LEGACY_INSTANCE_NAME, generic_read, 0, None,
                           open_existing, 0, None)
    if pipe in (None, invalid):
        return False                                   # no old copy is running
    pid = wintypes.ULONG(0)
    found = bool(k32.GetNamedPipeServerProcessId(pipe, ctypes.byref(pid)))
    k32.CloseHandle(pipe)
    if not found or pid.value in (0, os.getpid()):
        return False
    process = k32.OpenProcess(terminate | synchronize | query_limited, False, pid.value)
    if not process:
        log.warning("An older copy is running (process %d) but could not be closed.", pid.value)
        return False
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        name = ""
        if k32.QueryFullProcessImageNameW(process, 0, buffer, ctypes.byref(size)):
            name = os.path.basename(buffer.value).lower()
        if name not in ("mousepadrgb.exe", "pythonw.exe", "python.exe"):
            log.warning("Process %d holds the old program's name but is %r; left alone.",
                        pid.value, name)
            return False
        if not k32.TerminateProcess(process, 0):
            log.warning("The older copy (process %d) could not be closed.", pid.value)
            return False
        k32.WaitForSingleObject(process, 5000)
        log.info("Closed the older copy that was still running (process %d, %s).", pid.value, name)
        return True
    finally:
        k32.CloseHandle(process)


def install_exception_hook() -> None:
    def hook(kind, value, tb) -> None:
        text = "".join(traceback.format_exception(kind, value, tb))
        log.error("Unexpected error:\n%s", text)
        if QApplication.instance() is not None:
            QMessageBox.critical(None, APP_NAME, "Something went wrong:\n\n"
                                 f"{kind.__name__}: {value}\n\nDetails were written to the log "
                                 f"in {app_settings.data_dir() / 'logs'}.")
    sys.excepthook = hook


def run_update(package: Path | None) -> int:
    """`--update`: install the newest version without opening a window, then start it."""
    if package is None:
        log.error("--update only works in the downloaded package.")
        return 2
    try:
        info = updater.update(package)
    except updater.UpdateError as exc:
        log.info("Not updated: %s", exc)
        print(exc)
        return 1
    log.info("Updated from %s to %s; starting it.", VERSION, info.version)
    updater.start_installed(package)
    return 0


def run_selftest(app: QApplication, window, core, out_dir: Path) -> int:
    """Exercise the real app against whatever this computer really has plugged in."""
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict = {"app": f"{APP_NAME} {VERSION}", "python": sys.version.split()[0],
                     "platform": platform.platform(), "frozen": app_settings.is_frozen(),
                     "screens": [], "problems": []}

    def pump(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    try:
        window.show()
        deadline = time.monotonic() + 25
        while core.snapshot is None and time.monotonic() < deadline:
            pump(0.1)
        if core.snapshot is None:
            summary["problems"].append("The first device scan did not finish within 25 seconds.")
        else:
            summary["scan_notes"] = core.snapshot.notes
            summary["devices"] = [
                {"name": d.name, "bus": d.bus, "id": d.id_text, "kinds": d.kinds,
                 "support": d.support, "protocol": d.protocol} for d in core.snapshot.devices]
        for key, _text in window.NAV:
            window.show_page(key)
            pump(0.5)
            target = out_dir / f"{key}.png"
            if window.grab().save(str(target)):
                summary["screens"].append(target.name)
            else:
                summary["problems"].append(f"Could not save a picture of the {key} screen.")

        # The hardware investigation report, and the whole Hardware Setup page as one long picture.
        report = core.hardware_report()
        summary["investigation"] = {"design": report.design, "conclusion": report.conclusion,
                                    "findings": [f"{f.number}. {f.status}: {f.answer}" for f in report.findings]}
        (out_dir / "hardware-investigation-report.txt").write_text(report.text() + "\n", encoding="utf-8")
        window.show_page("hardware")
        size = window.size()
        window.resize(size.width(), 4600)
        pump(0.5)
        if window.grab().save(str(out_dir / "hardware-full.png")):
            summary["screens"].append("hardware-full.png")
        window.resize(size)
        pump(0.2)
        from interface import FindDialog, ReplugDialog
        dialog = FindDialog(core, window)
        dialog.show()
        deadline = time.monotonic() + 30
        while dialog._stage != "result" and time.monotonic() < deadline:
            pump(0.1)
        pump(0.3)
        if dialog._stage != "result":
            summary["problems"].append("The automatic search gave no answer within 30 seconds.")
        summary["search"] = {"verdict": core.found.verdict if core.found else None,
                             "says": dialog.head.text(),
                             "chosen": (core.mousepad or {}).get("name")}
        if dialog.grab().save(str(out_dir / "find-my-mouse-pad.png")):
            summary["screens"].append("find-my-mouse-pad.png")
        dialog.reject()
        dialog = ReplugDialog(core, window)
        dialog.show()
        pump(0.4)
        if dialog.grab().save(str(out_dir / "unplug-test.png")):
            summary["screens"].append("unplug-test.png")
        dialog.reject()
        summary["engine"] = {"state": core.status.state, "frames_sent": core.status.frames_sent}
        summary["report"] = core.report_text()
    except Exception:
        summary["problems"].append(traceback.format_exc())
    summary["ok"] = not summary["problems"]
    (out_dir / "selftest.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    window.quit()
    pump(0.3)
    return 0 if summary["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    for stream in ("stdout", "stderr"):          # started without a console (pythonw.exe)
        if getattr(sys, stream) is None:
            setattr(sys, stream, open(os.devnull, "w", encoding="utf-8"))
    parser = argparse.ArgumentParser(prog=APP_ID, description=APP_NAME)
    parser.add_argument("--minimized", action="store_true",
                        help="start in the notification area")
    parser.add_argument("--selftest", metavar="DIR", help="save screen pictures and a summary, then exit")
    parser.add_argument("--update", action="store_true",
                        help="install the newest version, if there is one, and start it")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    log_file = app_settings.setup_logging()
    install_exception_hook()
    package = updater.portable_root()
    if args.update:
        return run_update(package)
    updater.cleanup(package)                 # what the previous version left behind after an update
    if sys.platform == "win32":
        try:    # gives the window its own taskbar button and icon
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{ORG}.{APP_ID}")
        except Exception:
            pass

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(ORG)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")

    if not args.selftest:
        try:
            close_legacy_copy()
        except Exception:
            log.exception("Could not check for an older running copy")
    if not args.selftest and another_instance_running():
        return 0

    # Imported late so a second instance exits without loading the hardware layers.
    from app_core import AppCore
    from interface import MainWindow, app_icon

    log.info("%s %s starting (log: %s)", APP_NAME, VERSION, log_file)
    app.setWindowIcon(app_icon())
    core = AppCore()
    window = MainWindow(core)
    app.aboutToQuit.connect(core.shutdown)      # whatever way the app ends, stop the workers

    if args.selftest:
        core.start()
        return run_selftest(app, window, core, Path(args.selftest))

    server = listen_for_other_instances(window)
    core.start()
    minimized = args.minimized or bool(core.settings.get("start_minimized"))
    if minimized and window.tray is not None:
        pass                                   # stays in the notification area
    elif minimized:
        window.showMinimized()
    else:
        window.show_search_on_start = True     # first use: show what the search found, unasked
        window.show()
    if core.can_update and core.settings.get("check_updates_on_start"):
        QTimer.singleShot(6000, lambda: core.check_for_update(asked=False))
    QTimer.singleShot(0, window.refresh)
    code = app.exec()
    server.close()
    log.info("Closed.")
    return code


if __name__ == "__main__":
    sys.exit(main())
