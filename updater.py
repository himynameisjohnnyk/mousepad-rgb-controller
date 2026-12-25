"""Updates from inside the program, for the downloaded (portable) package.

The package is the Python runtime plus this app's own source in the `app`
folder.  A new version normally only changes that folder, so the program can
fetch it itself: a small file, from the project's own download folder, checked
against its published size and SHA-256 before anything is replaced.  That way
a new version does not have to be downloaded again through a web browser.

Nothing is installed without the user asking for it.  The only thing done
unasked, and only while the "check when the program starts" setting is on, is
reading one small text file that says which version is the newest.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from settings import VERSION

log = logging.getLogger("mprgb.update")

BASE_URL = "https://raw.githubusercontent.com/himynameisjohnnyk/mousepad-rgb-controller/main/download/"
LATEST = "latest.json"
RUNTIME_LEVEL_FILE = "level.txt"       # in the runtime folder; absent in the first packages (= 1)
MAX_INFO_BYTES = 16 * 1024
MAX_UPDATE_BYTES = 20 * 1024 * 1024
MAX_UNPACKED_BYTES = 60 * 1024 * 1024
MAX_FILES = 2000
_VERSION_RE = re.compile(r"^\d+(\.\d+){1,3}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


class UpdateError(Exception):
    """Something about the update was wrong.  The message is written for the user."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    file: str
    sha256: str
    size: int
    needs_runtime: int = 1

    @property
    def newer(self) -> bool:
        return parse_version(self.version) > parse_version(VERSION)


def parse_version(text: str) -> tuple[int, ...]:
    if not _VERSION_RE.match(text or ""):
        raise UpdateError(f"“{text}” is not a version number.")
    return tuple(int(part) for part in text.split("."))


def base_url() -> str:
    """The download folder.  It can be pointed at this computer itself, for testing only."""
    override = os.environ.get("MOUSEPADRGB_UPDATE_URL", "")
    if override:
        parsed = urlparse(override)
        if parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost"):
            return override if override.endswith("/") else override + "/"
        log.warning("Ignoring MOUSEPADRGB_UPDATE_URL: only this computer itself is accepted.")
    return BASE_URL


def portable_root(app_dir: Path | None = None) -> Path | None:
    """The package folder (the one holding `app` and `runtime`), or None when this copy of
    the program is not the downloaded package and so cannot update itself."""
    app_dir = Path(app_dir) if app_dir is not None else Path(__file__).resolve().parent
    root = app_dir.parent
    if app_dir.name == "app" and (root / "runtime" / "pythonw.exe").is_file():
        return root
    return None


def runtime_level(root: Path) -> int:
    try:
        return int((root / "runtime" / RUNTIME_LEVEL_FILE).read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return 1


def _fetch(url: str, limit: int, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "MousePadRGB-updater",
                                                   "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"The download server answered with error {exc.code}.") from exc
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise UpdateError("Could not reach the download server. Check the internet connection "
                          "and try again.") from exc
    if len(data) > limit:
        raise UpdateError("The download is larger than an update can be, so it was not used.")
    return data


def check(url: str | None = None, timeout: float = 15.0) -> UpdateInfo:
    """Ask the download folder which version is the newest."""
    raw = _fetch((url or base_url()) + LATEST, MAX_INFO_BYTES, timeout)
    try:
        data = json.loads(raw.decode("utf-8"))
        info = UpdateInfo(version=str(data["version"]), file=str(data["file"]),
                          sha256=str(data["sha256"]).lower(), size=int(data["size"]),
                          needs_runtime=int(data.get("needs_runtime", 1)))
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("The update information could not be read.") from exc
    parse_version(info.version)
    if (not _NAME_RE.match(info.file) or not re.fullmatch(r"[0-9a-f]{64}", info.sha256)
            or not 0 < info.size <= MAX_UPDATE_BYTES):
        raise UpdateError("The update information is not valid, so it was not used.")
    return info


def download(info: UpdateInfo, folder: Path, url: str | None = None, timeout: float = 60.0) -> Path:
    """Fetch the update and keep it only if it is exactly the published file."""
    data = _fetch((url or base_url()) + info.file, MAX_UPDATE_BYTES, timeout)
    if len(data) != info.size or hashlib.sha256(data).hexdigest() != info.sha256:
        raise UpdateError("The downloaded update does not match the published one, so it was "
                          "not used. Try again in a few minutes.")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / info.file
    target.write_bytes(data)
    return target


def _unpack(archive: Path, target: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        members = [m for m in z.infolist() if not m.is_dir()]
        if len(members) > MAX_FILES or sum(m.file_size for m in members) > MAX_UNPACKED_BYTES:
            raise UpdateError("The update is larger than an update can be, so it was not used.")
        for member in members:
            name = PurePosixPath(member.filename.replace("\\", "/"))
            if name.is_absolute() or ".." in name.parts or ":" in member.filename or not name.parts:
                raise UpdateError("The update contains a file outside the program's own folder, "
                                  "so it was not used.")
            destination = target.joinpath(*name.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(z.read(member))


def _validate(folder: Path, version: str) -> None:
    for needed in ("main.py", "settings.py", "interface.py"):
        if not (folder / needed).is_file():
            raise UpdateError("The update is incomplete, so it was not used.")
    found = re.search(r'^VERSION = "([^"]+)"', (folder / "settings.py").read_text(encoding="utf-8"), re.M)
    if not found or found.group(1) != version:
        raise UpdateError("The update is not the version it says it is, so it was not used.")
    for source in folder.rglob("*.py"):
        if "firmware" in source.relative_to(folder).parts:
            continue                    # runs on the controller board, not here
        try:
            compile(source.read_text(encoding="utf-8"), str(source), "exec")
        except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
            raise UpdateError("The update is damaged, so it was not used.") from exc


def install(archive: Path, root: Path, version: str) -> Path:
    """Replace the package's `app` folder with the update.  The previous one is kept next to
    it as `app.old` until the new version has started (see `cleanup`)."""
    app, new, old = root / "app", root / "app.new", root / "app.old"
    for leftover in (new, old):
        shutil.rmtree(leftover, ignore_errors=True)
    try:
        try:
            _unpack(archive, new)
        except (zipfile.BadZipFile, OSError) as exc:
            raise UpdateError("The update could not be unpacked, so nothing was changed.") from exc
        _validate(new, version)
        try:
            os.rename(app, old)
        except OSError:
            # Something holds the folder open: put the new files over the old ones instead.
            log.info("The app folder could not be moved aside; copying the new files over it.")
            try:
                shutil.copytree(app, old)
                shutil.copytree(new, app, dirs_exist_ok=True)
            except OSError as exc:
                if old.is_dir():        # put back whatever was already overwritten
                    shutil.copytree(old, app, dirs_exist_ok=True)
                raise UpdateError("The program's files could not be replaced, so the update was "
                                  "not installed.") from exc
            shutil.rmtree(new, ignore_errors=True)
            return app
        try:
            os.rename(new, app)
        except OSError as exc:
            os.rename(old, app)
            raise UpdateError("The program's files could not be replaced, so the update was "
                              "not installed.") from exc
        return app
    finally:
        if new.is_dir():
            shutil.rmtree(new, ignore_errors=True)


def cleanup(root: Path | None) -> None:
    """Remove what an earlier update left behind.  Called when a version starts."""
    if root is None:
        return
    for name in ("app.old", "app.new", "update"):
        shutil.rmtree(root / name, ignore_errors=True)


def update(root: Path, url: str | None = None, info: UpdateInfo | None = None) -> UpdateInfo:
    """Check, download and install in one go.  Raises UpdateError; returns what was installed."""
    info = info or check(url)
    if not info.newer:
        raise UpdateError(f"This is already the newest version ({VERSION}).")
    if info.needs_runtime > runtime_level(root):
        raise UpdateError(f"Version {info.version} needs the complete package to be downloaded "
                          "again; it cannot be installed from inside the program.")
    archive = download(info, root / "update", url)
    try:
        install(archive, root, info.version)
    finally:
        shutil.rmtree(root / "update", ignore_errors=True)
    log.info("Installed version %s over %s", info.version, VERSION)
    return info


def start_installed(root: Path, arguments: tuple[str, ...] = ()) -> None:
    """Start the version that is now in the `app` folder, separately from this process."""
    command = [str(root / "runtime" / "pythonw.exe"), str(root / "app" / "main.py"), *arguments]
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(command, cwd=str(root), creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
