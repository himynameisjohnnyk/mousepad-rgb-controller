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
from settings import APP_ID, APP_NAME, ORG, VERSION

log = logging.getLogger("mprgb.main")
INSTANCE_NAME = "MousePadRGB-single-instance"


def another_instance_running() -> bool:
    """If the app is already open, ask it to come to the front."""
    socket = QLocalSocket()
    socket.connectToServer(INSTANCE_NAME)
    if socket.waitForConnected(300):
        socket.write(b"show")
        socket.waitForBytesWritten(300)
        socket.disconnectFromServer()
        return True
    return False


def listen_for_other_instances(window) -> QLocalServer:
    QLocalServer.removeServer(INSTANCE_NAME)       # clears a stale name after a crash
    server = QLocalServer(window)

    def on_connection() -> None:
        connection = server.nextPendingConnection()
        if connection is not None:
            connection.disconnectFromServer()
        window.show_from_tray()

    server.newConnection.connect(on_connection)
    if not server.listen(INSTANCE_NAME):
        log.warning("Single-instance check unavailable: %s", server.errorString())
    return server


def install_exception_hook() -> None:
    def hook(kind, value, tb) -> None:
        text = "".join(traceback.format_exception(kind, value, tb))
        log.error("Unexpected error:\n%s", text)
        if QApplication.instance() is not None:
            QMessageBox.critical(None, APP_NAME, "Something went wrong:\n\n"
                                 f"{kind.__name__}: {value}\n\nDetails were written to the log "
                                 f"in {app_settings.data_dir() / 'logs'}.")
    sys.excepthook = hook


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
        from interface import ReplugDialog
        dialog = ReplugDialog(core, window)
        dialog.show()
        pump(0.4)
        if dialog.grab().save(str(out_dir / "find-my-mouse-pad.png")):
            summary["screens"].append("find-my-mouse-pad.png")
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
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    log_file = app_settings.setup_logging()
    install_exception_hook()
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
        window.show()
    QTimer.singleShot(0, window.refresh)
    code = app.exec()
    server.close()
    log.info("Closed.")
    return code


if __name__ == "__main__":
    sys.exit(main())
