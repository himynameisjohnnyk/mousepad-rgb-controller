"""Updating from inside the program: only the published file is ever installed, and a failed
update leaves the program exactly as it was."""
import hashlib
import importlib.util
import json
import threading
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import updater
from settings import VERSION

NEXT = ".".join(str(n) for n in (*updater.parse_version(VERSION)[:-1], updater.parse_version(VERSION)[-1] + 1))


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


@pytest.fixture
def site(tmp_path):
    """A download folder served over HTTP from this computer."""
    folder = tmp_path / "site"
    folder.mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield folder, f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()
    server.server_close()


def app_files(version: str, extra: dict | None = None) -> dict:
    files = {"main.py": "print('main')\n", "interface.py": "X = 1\n",
             "settings.py": f'APP = "x"\nVERSION = "{version}"\n',
             "data/devices.json": "{}", "firmware/pico_circuitpython/code.py": "import board\n"}
    files.update(extra or {})
    return files


def publish(folder: Path, version: str, files: dict | None = None, **overrides) -> dict:
    name = f"app-{version}.zip"
    with zipfile.ZipFile(folder / name, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in (files if files is not None else app_files(version)).items():
            z.writestr(path, text)
    data = (folder / name).read_bytes()
    info = {"version": version, "file": name, "sha256": hashlib.sha256(data).hexdigest(),
            "size": len(data), "needs_runtime": 1}
    info.update(overrides)
    (folder / "latest.json").write_text(json.dumps(info))
    return info


@pytest.fixture
def package(tmp_path):
    """An unpacked package with the running version in it."""
    root = tmp_path / "MousePadRGB"
    for path, text in app_files(VERSION, {"old_module.py": "OLD = True\n"}).items():
        target = root / "app" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (root / "runtime").mkdir()
    (root / "runtime" / "pythonw.exe").write_bytes(b"MZ")
    return root


def version_in(root: Path) -> str:
    return (root / "app" / "settings.py").read_text().split('VERSION = "')[1].split('"')[0]


def test_a_newer_version_is_found_downloaded_checked_and_installed(site, package):
    folder, url = site
    publish(folder, NEXT)
    info = updater.check(url)
    assert info.version == NEXT and info.newer and info.file == f"app-{NEXT}.zip"
    installed = updater.update(package, url)
    assert installed.version == NEXT and version_in(package) == NEXT
    assert not (package / "app" / "old_module.py").exists()            # the folder is replaced whole
    assert version_in_old(package) == VERSION                          # the previous one is kept…
    assert not (package / "update").exists() and not (package / "app.new").exists()
    updater.cleanup(package)                                           # …until the new one starts
    assert not (package / "app.old").exists() and version_in(package) == NEXT


def version_in_old(root: Path) -> str:
    return (root / "app.old" / "settings.py").read_text().split('VERSION = "')[1].split('"')[0]


def test_the_same_or_an_older_version_is_not_installed(site, package):
    folder, url = site
    publish(folder, VERSION)
    assert updater.check(url).newer is False
    with pytest.raises(updater.UpdateError, match="already the newest"):
        updater.update(package, url)
    publish(folder, "0.0.9")
    assert updater.check(url).newer is False
    assert version_in(package) == VERSION and not (package / "app.old").exists()


@pytest.mark.parametrize("damage", ["tampered", "truncated", "wrong-version", "broken-code",
                                    "escapes", "incomplete", "not-a-zip"])
def test_a_wrong_or_damaged_update_changes_nothing(site, package, damage):
    folder, url = site
    before = {p.relative_to(package): p.read_bytes() for p in package.rglob("*") if p.is_file()}
    archive = folder / f"app-{NEXT}.zip"
    if damage == "tampered":
        publish(folder, NEXT)
        with zipfile.ZipFile(archive, "a") as z:                       # changed after it was published
            z.writestr("extra.py", "import os\n")
    elif damage == "truncated":
        publish(folder, NEXT)
        archive.write_bytes(archive.read_bytes()[:-20])
    elif damage == "wrong-version":
        publish(folder, NEXT, app_files("9.9.9"))
    elif damage == "broken-code":
        publish(folder, NEXT, app_files(NEXT, {"effects.py": "def broken(:\n"}))
    elif damage == "escapes":
        publish(folder, NEXT, app_files(NEXT, {"../runtime/evil.py": "x = 1\n"}))
    elif damage == "incomplete":
        files = app_files(NEXT)
        del files["interface.py"]
        publish(folder, NEXT, files)
    else:
        archive.write_bytes(b"this is not a zip file at all")
        data = archive.read_bytes()
        (folder / "latest.json").write_text(json.dumps({
            "version": NEXT, "file": archive.name, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}))
    with pytest.raises(updater.UpdateError):
        updater.update(package, url)
    after = {p.relative_to(package): p.read_bytes() for p in package.rglob("*") if p.is_file()}
    assert after == before and not (package / "runtime" / "evil.py").exists()
    assert sorted(p.name for p in package.iterdir()) == ["app", "runtime"]


def test_bad_update_information_is_refused(site, package):
    folder, url = site
    with pytest.raises(updater.UpdateError, match="error 404"):
        updater.check(url)                                             # nothing published
    for text in ("not json", "[]", json.dumps({"version": NEXT}),
                 json.dumps({"version": "1.x", "file": "a.zip", "sha256": "0" * 64, "size": 5}),
                 json.dumps({"version": NEXT, "file": "../a.zip", "sha256": "0" * 64, "size": 5}),
                 json.dumps({"version": NEXT, "file": "a.zip", "sha256": "abc", "size": 5}),
                 json.dumps({"version": NEXT, "file": "a.zip", "sha256": "0" * 64, "size": 10**9})):
        (folder / "latest.json").write_text(text)
        with pytest.raises(updater.UpdateError):
            updater.check(url)
    with pytest.raises(updater.UpdateError, match="Could not reach"):
        updater.check("http://127.0.0.1:9/", timeout=2)                # nothing listens there


def test_an_update_that_needs_a_newer_runtime_is_left_to_a_full_download(site, package):
    folder, url = site
    publish(folder, NEXT, needs_runtime=2)
    with pytest.raises(updater.UpdateError, match="complete package"):
        updater.update(package, url)
    assert version_in(package) == VERSION
    (package / "runtime" / "level.txt").write_text("2\n")
    assert updater.runtime_level(package) == 2
    assert updater.update(package, url).version == NEXT


def test_only_the_package_updates_itself_and_only_from_the_real_address(package, monkeypatch, tmp_path):
    assert updater.portable_root(package / "app") == package
    assert updater.portable_root(tmp_path) is None                     # a source checkout, say
    assert updater.portable_root() is None                             # these tests run from source
    assert updater.base_url() == updater.BASE_URL and updater.BASE_URL.startswith("https://")
    monkeypatch.setenv("MOUSEPADRGB_UPDATE_URL", "http://127.0.0.1:8123")
    assert updater.base_url() == "http://127.0.0.1:8123/"
    for elsewhere in ("http://example.com/x/", "https://127.0.0.1.example.com/", "ftp://127.0.0.1/"):
        monkeypatch.setenv("MOUSEPADRGB_UPDATE_URL", elsewhere)
        assert updater.base_url() == updater.BASE_URL


def test_packaging_announces_exactly_the_update_it_wrote(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "make_portable", Path(__file__).parent.parent / "tools" / "make_portable.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    app, out = tmp_path / "app", tmp_path / "out"
    out.mkdir()
    for path, text in app_files("1.2.3", {"__pycache__/x.pyc": "junk"}).items():
        (app / path).parent.mkdir(parents=True, exist_ok=True)
        (app / path).write_text(text)
    (out / "app-0.0.1.zip").write_text("an older update")
    archive, latest = tool.write_update(app, out)
    info = json.loads(latest.read_text())
    assert archive.name == info["file"] == "app-1.2.3.zip" and info["version"] == "1.2.3"
    assert info["size"] == archive.stat().st_size and info["needs_runtime"] == tool.RUNTIME_LEVEL
    assert info["sha256"] == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sorted(p.name for p in out.iterdir()) == ["app-1.2.3.zip", "latest.json"]
    with zipfile.ZipFile(archive) as z:
        assert "main.py" in z.namelist() and not any("__pycache__" in n for n in z.namelist())


def test_settings_screen_offers_the_update_and_installs_it_on_a_click(qapp, pump, site, package,
                                                                       tmp_path, monkeypatch):
    folder, url = site
    monkeypatch.setenv("MOUSEPADRGB_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("MOUSEPADRGB_UPDATE_URL", url)
    monkeypatch.setattr(updater, "portable_root", lambda app_dir=None: package)
    started = []
    monkeypatch.setattr(updater, "start_installed", lambda root, arguments=(): started.append(root))
    from app_core import AppCore
    from interface import MainWindow
    core = AppCore()
    window = MainWindow(core)
    quits = []
    monkeypatch.setattr(window, "quit", lambda: quits.append(True))
    page = window.pages["settings"]
    assert page.update_check.isEnabled() and page.update_now.isHidden()

    page._check_update()                                               # nothing published yet
    assert pump(lambda: not core.update_busy and "error 404" in page.update_status.text())
    assert page.update_now.isHidden() and page.update_check.isEnabled()

    publish(folder, VERSION)
    page._check_update()
    assert pump(lambda: "the newest one" in page.update_status.text())

    publish(folder, NEXT)
    page._check_update()
    assert pump(lambda: f"Version {NEXT} is available" in page.update_status.text())
    assert not page.update_now.isHidden() and version_in(package) == VERSION    # nothing unasked
    page.update_now.click()
    assert pump(lambda: bool(quits))
    assert version_in(package) == NEXT and started == [package]
    assert "Restarting" in page.update_status.text()
    core.shutdown()
