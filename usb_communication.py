"""Transports: how bytes actually reach a device.

* HidTransport    - HID reports through the Windows HID stack (hidapi).  Works for
                    USB and Bluetooth HID alike and needs no driver changes.
* SerialTransport - a USB serial (CDC) port, used by the add-on controller board.
* BackgroundTasks - runs slow device work off the user-interface thread.

WinUSB/libusb is intentionally used for reading descriptors only (see
usb_detection.py).  Talking to a vendor-specific USB interface would require
replacing the device's driver, which this app never does.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from PySide6.QtCore import QObject, Qt, Signal

log = logging.getLogger("mprgb.comm")


class TransportError(OSError):
    pass


# ---------------------------------------------------------------------------
# HID
# ---------------------------------------------------------------------------

class HidTransport:
    """One HID top-level collection, opened by its system path."""

    def __init__(self, path: bytes):
        self.path = path
        self._dev = None
        self._lock = threading.Lock()

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    def open(self) -> None:
        import hid
        dev = hid.device()
        try:
            dev.open_path(self.path)
        except (OSError, ValueError) as exc:
            raise TransportError(f"Could not open the HID interface: {exc}") from exc
        self._dev = dev

    def close(self) -> None:
        with self._lock:
            dev, self._dev = self._dev, None
        if dev is not None:
            try:
                dev.close()
            except (OSError, ValueError):
                pass

    def _require(self):
        if self._dev is None:
            raise TransportError("The HID interface is not open.")
        return self._dev

    def _error(self, dev, what: str) -> TransportError:
        try:
            reason = dev.error()
        except Exception:
            reason = ""
        return TransportError(f"{what} failed" + (f": {reason}" if reason else "."))

    def report_descriptor(self) -> bytes:
        """The report descriptor as the operating system presents it (read-only)."""
        with self._lock:
            dev = self._require()
            try:
                return bytes(dev.get_report_descriptor())
            except (OSError, ValueError) as exc:
                raise TransportError(f"Could not read the HID report descriptor: {exc}") from exc

    def get_feature_report(self, report_id: int, length: int) -> bytes:
        with self._lock:
            dev = self._require()
            try:
                data = dev.get_feature_report(report_id, length)
            except (OSError, ValueError) as exc:
                raise TransportError(f"Reading feature report {report_id} failed: {exc}") from exc
            if not data:
                raise self._error(dev, f"Reading feature report {report_id}")
            return bytes(data)

    def send_feature_report(self, data: bytes) -> None:
        with self._lock:
            dev = self._require()
            try:
                written = dev.send_feature_report(bytes(data))
            except (OSError, ValueError) as exc:
                raise TransportError(f"Sending feature report {data[0]} failed: {exc}") from exc
            if written < 0:
                raise self._error(dev, f"Sending feature report {data[0]}")

    def write(self, data: bytes) -> None:
        with self._lock:
            dev = self._require()
            try:
                written = dev.write(bytes(data))
            except (OSError, ValueError) as exc:
                raise TransportError(f"Sending output report {data[0]} failed: {exc}") from exc
            if written < 0:
                raise self._error(dev, f"Sending output report {data[0]}")


# ---------------------------------------------------------------------------
# Serial
# ---------------------------------------------------------------------------

class SerialTransport:
    """Line-based text exchange over a serial port."""

    def __init__(self, port: str, baudrate: int = 115200):
        self.port = port
        self.baudrate = baudrate
        self._ser = None
        self._lock = threading.Lock()
        self._pending = b""

    @property
    def is_open(self) -> bool:
        return self._ser is not None

    def open(self) -> None:
        import serial
        try:
            self._ser = serial.Serial(self.port, self.baudrate, timeout=0.05, write_timeout=1.0)
        except (serial.SerialException, OSError, ValueError) as exc:
            raise TransportError(f"Could not open {self.port}: {exc}") from exc
        self._pending = b""

    def close(self) -> None:
        with self._lock:
            ser, self._ser = self._ser, None
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass

    def _require(self):
        if self._ser is None:
            raise TransportError(f"{self.port} is not open.")
        return self._ser

    def drain(self, quiet_for: float = 0.15, limit: float = 1.0) -> None:
        """Discard anything the device has already sent (boot messages and the like)."""
        with self._lock:
            ser = self._require()
            deadline = time.monotonic() + limit
            last = time.monotonic()
            try:
                while time.monotonic() < deadline and time.monotonic() - last < quiet_for:
                    if ser.read(256):
                        last = time.monotonic()
            except Exception as exc:
                raise TransportError(f"Reading from {self.port} failed: {exc}") from exc
            self._pending = b""

    def send_line(self, line: str) -> None:
        with self._lock:
            ser = self._require()
            try:
                ser.write(line.encode("ascii") + b"\n")
                ser.flush()
            except Exception as exc:
                raise TransportError(f"Writing to {self.port} failed: {exc}") from exc

    def read_line(self, timeout: float) -> str | None:
        """Next complete line, or None if nothing arrived in time."""
        with self._lock:
            ser = self._require()
            deadline = time.monotonic() + timeout
            while True:
                if b"\n" in self._pending:
                    line, self._pending = self._pending.split(b"\n", 1)
                    return line.decode("ascii", "replace").strip()
                if time.monotonic() >= deadline:
                    return None
                try:
                    chunk = ser.read(256)
                except Exception as exc:
                    raise TransportError(f"Reading from {self.port} failed: {exc}") from exc
                if chunk:
                    self._pending += chunk
                    if len(self._pending) > 65536:
                        self._pending = self._pending[-4096:]

    def request(self, line: str, timeout: float = 1.0,
                accept: Callable[[str], bool] | None = None) -> str:
        """Send a line and return the first reply that starts with OK or ERR."""
        self.send_line(line)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TransportError(f"No reply from {self.port} to “{line.split()[0]}”.")
            reply = self.read_line(remaining)
            if reply is None:
                continue
            if accept is not None:
                if accept(reply):
                    return reply
            elif reply.startswith(("OK", "ERR")):
                return reply


# ---------------------------------------------------------------------------
# Background work
# ---------------------------------------------------------------------------

class BackgroundTasks(QObject):
    """Run a function on a worker thread and deliver its result on the UI thread."""

    _finished = Signal(int, object, object)

    def __init__(self, parent: QObject | None = None, workers: int = 2):
        super().__init__(parent)
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mprgb-task")
        self._callbacks: dict[int, Callable] = {}
        self._next = 0
        self._finished.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def run(self, fn: Callable, on_done: Callable[[object, BaseException | None], None]) -> None:
        self._next += 1
        task_id = self._next
        self._callbacks[task_id] = on_done

        def work():
            try:
                result, error = fn(), None
            except BaseException as exc:  # delivered to the caller, never swallowed
                log.exception("Background task failed")
                result, error = None, exc
            try:
                self._finished.emit(task_id, result, error)
            except RuntimeError:
                pass  # the application is shutting down

        self._pool.submit(work)

    def _deliver(self, task_id: int, result, error) -> None:
        callback = self._callbacks.pop(task_id, None)
        if callback is not None:
            callback(result, error)

    def shutdown(self) -> None:
        self._callbacks.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
