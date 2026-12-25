"""The desktop interface.  Screens only: all device work happens in app_core and below."""
from __future__ import annotations

import re
import time

from PySide6.QtCore import QRegularExpression, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (QAction, QColor, QConicalGradient, QDesktopServices, QGuiApplication,
                           QIcon, QPainter, QPen, QPixmap, QRegularExpressionValidator)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
                               QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                               QFrame, QGridLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QListWidget, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
                               QStackedWidget, QSystemTrayIcon, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

import diagnostics
import effects
import external_controller
import hardware_investigation
import settings as app_settings
import theme
import updater
from app_core import AppCore
from device_database import FEATURES
from effects import EFFECTS, LightingState
from network_lighting import valid_host
from profiles import ProfileError
from settings import APP_NAME, VERSION
from usb_detection import AutoFind, DetectedDevice, unidentified
from widgets import (Card, ColorList, ColorPicker, LabeledSlider, PadPreview, Swatch,
                     WiringDiagram, label, qcolor, restyle, to_hex, to_rgb)

RGB = tuple[int, int, int]
PREVIEW_ZONES = 24
PREVIEW_NOTE = "PREVIEW ONLY · NOTHING IS BEING SENT TO A DEVICE"


def app_icon() -> QIcon:
    """The app icon, drawn in code so no image file has to ship beside the program."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        m = size * 0.10
        r = size * 0.22
        p.setBrush(QColor("#12151D"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(m, m * 2.2, size - 2 * m, size - 4.4 * m, r, r)
        colors = ["#FF2E88", "#7C4DFF", "#00B4FF", "#00E5A0"]
        grad = QConicalGradient(size / 2, size / 2, 45)
        for i, c in enumerate(colors + colors[:1]):
            grad.setColorAt(i / len(colors), QColor(c))
        pen = QPen(grad, max(1.5, size * 0.085))
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(m, m * 2.2, size - 2 * m, size - 4.4 * m, r, r)
        p.end()
        icon.addPixmap(pm)
    return icon


def protocol_name(core: AppCore, key: str | None) -> str:
    info = core.db.protocol(key) if key else None
    return info.name if info else "—"


def summarize(core: AppCore) -> tuple[str, str, str]:
    """(level, headline, detail) describing where things stand right now."""
    s = core.status
    pad = core.mousepad
    if s.state == "connected":
        key = pad["match_id"] if pad else ""
        seen = core.db.physically_verified(key) if key else False
        detail = f"{protocol_name(core, s.protocol)} · {s.zones} lighting zone(s)."
        detail += (" You confirmed by eye that the colours change."
                   if seen else " Commands are being accepted. Whether the LEDs really follow "
                                "has not been confirmed by eye yet (Diagnostics → Run colour check).")
        return "Good", f"Connected to {s.label}", detail
    if s.state == "needs-setup":
        return "Warn", f"{s.label} is connected but not set up", \
            "Open Hardware Setup and tell the board what LEDs are wired to it."
    if s.state == "connecting":
        return "Warn", f"Connecting to {s.label}…", ""
    if pad and s.state == "error":
        return "Bad", f"{pad.get('name', 'The lighting device')} is not reachable", \
            (s.error or "It will be reconnected automatically when it returns.")
    if pad:
        return "Warn", f"Waiting for {pad.get('name', 'the lighting device')}", \
            "It is not in the device list right now. Lighting is restored when it appears."
    found = core.found
    if found is None:
        return "Muted", "Searching for your mouse pad…", \
            "Looking at everything connected by USB and Bluetooth."
    if found.usable:
        names = ", ".join(d.name for d in found.usable)
        return "Warn", "Lighting was found: choose which one to use", \
            f"{names}. Press “Find my mouse pad” and choose the one that is your mouse pad."
    if power_only_confirmed(core):
        return "Warn", "Your mouse pad only takes power from USB", \
            ("The unplug/replug test found no device behind its cable, so no program can reach "
             "its lights directly. Hardware Setup shows how to add a controller this app can drive.")
    if found.possible:
        return "Warn", "Something that may be your mouse pad was found", \
            (f"{found.possible[0].name} is connected, but its lights cannot be controlled. "
             "Press “Find my mouse pad” to see why.")
    return "Muted", "Searched: no mouse pad found", \
        (f"Looked at {plural(found.looked_at, 'device')} connected by USB and Bluetooth. None is a "
         "mouse pad or has lights a program can control. Press “Find my mouse pad” to see what "
         "was found and what to do next.")


def plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def power_only_confirmed(core: AppCore) -> bool:
    replug = core.settings.get("replug_result")
    return isinstance(replug, dict) and replug.get("verdict") == "power-only"


PLAIN_KINDS = {
    "Keyboard": "keyboard", "Mouse": "mouse", "Storage": "storage drive", "Audio": "sound device",
    "Camera": "camera", "USB hub": "USB hub", "Bluetooth adapter": "Bluetooth adapter",
    "Game controller": "game controller", "Security key": "security key", "Printer": "printer",
    "Network adapter": "network adapter", "Touchpad / touchscreen": "touchpad",
    "Headset": "headset", "Serial port": "serial device", "Lighting (LampArray)": "lighting",
    "WLED controller": "Wi-Fi light controller",
}


def plain_kind(device: DetectedDevice) -> str:
    """What a device is, in everyday words."""
    if unidentified(device):
        return "did not say what it is"
    words = [PLAIN_KINDS[k] for k in device.kinds if k in PLAIN_KINDS]
    return " and ".join(words[:3]) if words else "type not stated"


def device_line(device: DetectedDevice) -> str:
    return f"{device.name} ({plain_kind(device)}, {device.bus_label})"


class Page(QWidget):
    """A scrollable page with a title and a one-line explanation."""

    def __init__(self, title: str, hint: str, core: AppCore):
        super().__init__()
        self.core = core
        self.setObjectName("Page")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        inner = QWidget()
        inner.setObjectName("Page")
        scroll.setWidget(inner)
        self.layout_ = QVBoxLayout(inner)
        self.layout_.setContentsMargins(28, 24, 28, 24)
        self.layout_.setSpacing(16)
        self.layout_.addWidget(label(title, "PageTitle", wrap=False))
        if hint:
            self.layout_.addWidget(label(hint, "PageHint"))

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.layout_.addWidget(widget, stretch)
        return widget

    def refresh(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

class DashboardPage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Dashboard", "Your mouse pad lighting at a glance.", core)
        self.window_ = window
        self.banner = label("", "Banner")
        self.add(self.banner)

        preview_card = Card("Mouse pad lighting preview")
        self.preview = PadPreview()
        self.preview.setMinimumHeight(250)
        preview_card.add(self.preview, 1)
        self.add(preview_card, 1)

        row = QHBoxLayout()
        row.setSpacing(16)
        look = Card("Current look")
        top = QHBoxLayout()
        self.swatch = Swatch((0, 0, 0), 44)
        self.swatch.setToolTip("Open Lighting Studio")
        self.swatch.clicked.connect(lambda: window.show_page("studio"))
        col = QVBoxLayout()
        self.effect_label = label("", "Big", wrap=False)
        self.color_label = label("", "Muted", wrap=False)
        col.addWidget(self.effect_label)
        col.addWidget(self.color_label)
        top.addWidget(self.swatch)
        top.addLayout(col, 1)
        look.body.addLayout(top)
        self.brightness = LabeledSlider("Brightness", 0, 100, "%")
        self.speed = LabeledSlider("Effect speed", 1, 100)
        self.brightness.valueChanged.connect(lambda v: self._edit(brightness=v))
        self.speed.valueChanged.connect(lambda v: self._edit(speed=v))
        look.add(self.brightness)
        look.add(self.speed)
        row.addWidget(look, 1)

        conn = Card("Connection")
        self.conn_head = label("", "Muted")
        self.conn_detail = label("", "Muted")
        self.conn_facts = label("", "Muted")
        conn.add(self.conn_head)
        conn.add(self.conn_detail)
        conn.add(self.conn_facts)
        conn.body.addStretch(1)
        find = QPushButton("Find my mouse pad")
        find.setObjectName("Primary")
        find.clicked.connect(window.find_mousepad)
        conn.add(find)
        row.addWidget(conn, 1)

        compat = Card("Device compatibility")
        self.compat_head = label("", "Muted")
        self.compat_detail = label("", "Muted")
        compat.add(self.compat_head)
        compat.add(self.compat_detail)
        compat.body.addStretch(1)
        devices = QPushButton("Open Devices")
        devices.clicked.connect(lambda: window.show_page("devices"))
        compat.add(devices)
        row.addWidget(compat, 1)
        self.layout_.addLayout(row)

    def _edit(self, **changes) -> None:
        if getattr(self, "_loading", False):
            return
        self.core.update_state(**changes)

    def refresh(self) -> None:
        core = self.core
        state = core.state
        self._loading = True
        self.brightness.set_value(state.brightness)
        self.speed.set_value(state.speed)
        self._loading = False
        info = EFFECTS[state.effect]
        self.speed.setEnabled(info.animated)
        self.effect_label.setText(info.name + (f"  ·  {core.profile_name}" if core.profile_name else ""))
        if info.uses_color:
            self.swatch.set_color(state.color)
            self.color_label.setText(f"Colour {to_hex(state.color)}")
        elif info.uses_colors:
            self.swatch.set_color(state.colors[0])
            self.color_label.setText(f"{len(state.colors)} colours")
        else:
            self.swatch.set_color(effects.hue((time.time() / 6) % 1))
            self.color_label.setText("All colours" if state.effect != "zones" else "Per-zone colours")

        level, head, detail = summarize(core)
        s = core.status
        self.conn_head.setText(head)
        restyle(self.conn_head, level if level != "Muted" else "Big")
        self.conn_detail.setText(detail)
        facts = list(s.facts) if s.connected else []
        if s.connected and s.frames_sent:
            facts.append(f"{s.frames_sent} lighting update(s) sent this session")
        if s.connected and s.dim_factor < 0.999:
            facts.append(f"Dimmed to {s.dim_factor * 100:.0f}% to stay within the USB power limit")
        self.conn_facts.setText("\n".join(facts))

        if s.connected:
            self.banner.setText(f"Live: this look is being sent to {s.label}.")
            restyle(self.banner, "BannerGood")
        else:
            self.banner.setText("Preview only. Nothing is being sent to any hardware until a "
                                "compatible lighting device is connected and chosen.")
            restyle(self.banner, "Banner")

        pad_dev = core.mousepad_device()
        replug = core.settings.get("replug_result")
        if pad_dev is not None:
            self.compat_head.setText(diagnostics.SUPPORT_LABELS.get(pad_dev.support, pad_dev.support))
            restyle(self.compat_head, "Good" if pad_dev.support == "supported" else "Warn")
            self.compat_detail.setText(f"{pad_dev.name}: {pad_dev.support_reason}")
        elif isinstance(replug, dict):
            if replug.get("verdict") == "power-only":
                self.compat_head.setText("Power only: not controllable by software alone")
                restyle(self.compat_head, "Warn")
                self.compat_detail.setText(f"Tested {replug.get('when')}. The pad never appears as a "
                                           "device, so there is nothing for a program to talk to. "
                                           "An add-on controller makes it controllable.")
            else:
                names = "; ".join(replug.get("devices") or [])
                self.compat_head.setText("Your mouse pad talks to the computer")
                restyle(self.compat_head, "Good")
                self.compat_detail.setText(f"Tested {replug.get('when')}: {names}")
        else:
            self.compat_head.setText("Searching automatically")
            restyle(self.compat_head, "Big")
            self.compat_detail.setText("The search runs by itself when the app opens and whenever "
                                       "something is plugged in. A mouse pad whose wire only brings "
                                       "power stays invisible to it; the unplug test inside “Find "
                                       "my mouse pad” confirms that case.")


# ---------------------------------------------------------------------------
# Lighting Studio
# ---------------------------------------------------------------------------

class StudioPage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Lighting Studio", "Choose colours and effects.", core)
        self._loading = False
        self._zone = 0
        self.banner = label("", "Banner")
        self.add(self.banner)

        columns = QHBoxLayout()
        columns.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(16)
        right = QVBoxLayout()
        right.setSpacing(16)
        columns.addLayout(left, 3)
        columns.addLayout(right, 2)
        self.layout_.addLayout(columns, 1)

        pcard = Card("Preview")
        self.preview = PadPreview()
        self.preview.setMinimumHeight(200)
        self.preview.zoneClicked.connect(self._zone_clicked)
        pcard.add(self.preview, 1)
        left.addWidget(pcard, 1)

        ecard = Card("Effect")
        grid = QGridLayout()
        grid.setSpacing(8)
        self.effect_group = QButtonGroup(self)
        self.effect_group.setExclusive(True)
        self.effect_buttons: dict[str, QPushButton] = {}
        for i, (key, info) in enumerate(EFFECTS.items()):
            b = QPushButton(info.name)
            b.setObjectName("Effect")
            b.setCheckable(True)
            b.setToolTip(info.description)
            b.clicked.connect(lambda _=False, k=key: self._set_effect(k))
            self.effect_group.addButton(b)
            self.effect_buttons[key] = b
            grid.addWidget(b, i // 3, i % 3)
        ecard.body.addLayout(grid)
        self.effect_note = label("", "Muted")
        ecard.add(self.effect_note)
        left.addWidget(ecard)

        ccard = Card("Colour")
        self.target_label = label("", "Muted")
        ccard.add(self.target_label)
        self.picker = ColorPicker()
        self.picker.setMinimumHeight(190)
        self.picker.colorChanged.connect(self._picked)
        ccard.add(self.picker, 1)
        row = QHBoxLayout()
        self.hex = QLineEdit()
        self.hex.setMaxLength(7)
        self.hex.setFixedWidth(92)
        self.hex.setPlaceholderText("#RRGGBB")
        self.hex.setValidator(QRegularExpressionValidator(QRegularExpression("#?[0-9A-Fa-f]{6}")))
        self.hex.editingFinished.connect(self._hex_entered)
        row.addWidget(QLabel("Hex"))
        row.addWidget(self.hex)
        row.addStretch(1)
        ccard.body.addLayout(row)
        row = QHBoxLayout()
        self.spins: list[QSpinBox] = []
        for name in ("Red", "Green", "Blue"):
            row.addWidget(QLabel(name))
            sp = QSpinBox()
            sp.setRange(0, 255)
            sp.setMinimumWidth(58)
            sp.valueChanged.connect(self._spin_changed)
            self.spins.append(sp)
            row.addWidget(sp, 1)
        ccard.body.addLayout(row)
        right.addWidget(ccard, 1)

        self.list_card = Card("Colour list (gradient and sequences)")
        self.color_list = ColorList()
        self.color_list.changed.connect(self._list_changed)
        self.color_list.selected.connect(lambda _i: self.refresh())
        self.list_card.add(self.color_list)
        right.addWidget(self.list_card)

        scard = Card("Brightness and speed")
        self.brightness = LabeledSlider("Brightness", 0, 100, "%")
        self.speed = LabeledSlider("Animation speed", 1, 100)
        self.brightness.valueChanged.connect(lambda v: self._edit(brightness=v))
        self.speed.valueChanged.connect(lambda v: self._edit(speed=v))
        scard.add(self.brightness)
        scard.add(self.speed)
        right.addWidget(scard)

    # -- which colour is being edited ------------------------------------------
    def _target(self) -> str:
        state = self.core.state
        if state.effect == "zones":
            return "zone"
        return "list" if EFFECTS[state.effect].uses_colors else "main"

    def _current_color(self) -> RGB:
        state = self.core.state
        target = self._target()
        if target == "zone":
            zones = self._zone_colors()
            return zones[min(self._zone, len(zones) - 1)]
        if target == "list":
            return state.colors[min(self.color_list.index(), len(state.colors) - 1)]
        return state.color

    def _zone_colors(self) -> list[RGB]:
        state = self.core.state
        n = max(1, self.core.zones)
        zones = list(state.zone_colors[:n])
        return zones + [state.color] * (n - len(zones))

    def _apply_color(self, rgb: RGB) -> None:
        target = self._target()
        if target == "zone":
            zones = self._zone_colors()
            zones[min(self._zone, len(zones) - 1)] = rgb
            self.core.update_state(zone_colors=zones)
        elif target == "list":
            colors = list(self.core.state.colors)
            colors[min(self.color_list.index(), len(colors) - 1)] = rgb
            self.core.update_state(colors=colors)
        else:
            self.core.update_state(color=rgb)

    # -- edits ---------------------------------------------------------------
    def _edit(self, **changes) -> None:
        if not self._loading:
            self.core.update_state(**changes)

    def _set_effect(self, key: str) -> None:
        if not self._loading:
            self.core.update_state(effect=key)

    def _picked(self, rgb) -> None:
        if not self._loading:
            self._apply_color(tuple(rgb))

    def _hex_entered(self) -> None:
        text = self.hex.text().lstrip("#")
        if not self._loading and re.fullmatch(r"[0-9A-Fa-f]{6}", text):
            self._apply_color((int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)))

    def _spin_changed(self, _value: int) -> None:
        if not self._loading:
            self._apply_color((self.spins[0].value(), self.spins[1].value(), self.spins[2].value()))

    def _list_changed(self, colors: list) -> None:
        if not self._loading:
            self.core.update_state(colors=[tuple(c) for c in colors])

    def _zone_clicked(self, zone: int) -> None:
        self._zone = zone
        self.refresh()

    def refresh(self) -> None:
        core = self.core
        state = core.state
        zones = core.zones
        self._loading = True
        try:
            for key, button in self.effect_buttons.items():
                button.setChecked(key == state.effect)
            # Per-zone colours are only offered when real hardware reports 2+ zones.
            zone_button = self.effect_buttons["zones"]
            zone_button.setEnabled(zones > 1 or state.effect == "zones")
            zone_button.setToolTip(EFFECTS["zones"].description if zones > 1 else
                                   "Needs a connected device that reports more than one lighting zone.")
            info = EFFECTS[state.effect]
            notes = [info.description]
            if core.status.connected and zones == 1 and info.single_zone_note:
                notes.append(info.single_zone_note)
            if not core.status.connected and info.needs_zones:
                notes.append("How this looks on real hardware depends on how many lighting "
                             "zones the device reports once one is connected.")
            self.effect_note.setText(" ".join(notes))

            target = self._target()
            editable = info.uses_color or info.uses_colors or (target == "zone" and zones > 1)
            self.picker.setEnabled(editable)
            self.hex.setEnabled(editable)
            for sp in self.spins:
                sp.setEnabled(editable)
            if target == "zone":
                self._zone = min(self._zone, max(0, zones - 1))
                self.target_label.setText(
                    f"Editing zone {self._zone + 1} of {zones}. Click a zone on the preview to pick it."
                    if zones > 1 else "Connect a device with more than one zone to set zones separately.")
            elif target == "list":
                self.target_label.setText(f"Editing colour {self.color_list.index() + 1} of the list below.")
            elif info.uses_color:
                self.target_label.setText("Editing the main colour.")
            else:
                self.target_label.setText("This effect chooses its own colours.")
            self.preview.set_pickable(target == "zone" and zones > 1, self._zone)

            self.color_list.set_colors(state.colors)
            self.list_card.setVisible(info.uses_colors)
            rgb = self._current_color()
            self.picker.set_color(rgb)
            if not self.hex.hasFocus():
                self.hex.setText(to_hex(rgb))
            for sp, v in zip(self.spins, rgb):
                sp.setValue(v)
            self.brightness.set_value(state.brightness)
            self.speed.set_value(state.speed)
            self.speed.setEnabled(info.animated)
        finally:
            self._loading = False
        if core.status.connected:
            self.banner.setText(f"Live: changes are sent to {core.status.label} as you make them.")
            restyle(self.banner, "BannerGood")
        else:
            self.banner.setText("Preview only. Your choices are saved and will be sent as soon as a "
                                "compatible lighting device is connected.")
            restyle(self.banner, "Banner")


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------

class DevicesPage(Page):
    COLUMNS = ["Device", "Manufacturer", "VID:PID", "Connection", "Data communication", "Lighting control"]

    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Devices", "Everything the computer can talk to over USB and Bluetooth, "
                         "plus lighting controllers found on your network.", core)
        self.window_ = window
        self._selected_key = ""
        buttons = QHBoxLayout()
        find = QPushButton("Find my mouse pad")
        find.setObjectName("Primary")
        find.clicked.connect(window.find_mousepad)
        rescan = QPushButton("Scan again")
        rescan.clicked.connect(lambda: core.rescan())
        self.net = QPushButton("Scan network for controllers")
        self.net.clicked.connect(lambda: core.rescan(network=True))
        add = QPushButton("Add network address…")
        add.clicked.connect(self._add_host)
        for b in (find, rescan, self.net, add):
            buttons.addWidget(b)
        buttons.addStretch(1)
        self.layout_.addLayout(buttons)
        self.count = label("", "Muted")
        self.add(self.count)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(len(self.COLUMNS))
        self.tree.setHeaderLabels(self.COLUMNS)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setMinimumHeight(230)
        self.tree.itemSelectionChanged.connect(self._selection_changed)
        self.add(self.tree, 2)

        actions = QHBoxLayout()
        self.use = QPushButton("Use for lighting")
        self.use.setObjectName("Primary")
        self.use.clicked.connect(self._use)
        self.stop = QPushButton("Stop using")
        self.stop.clicked.connect(core.forget_device)
        self.investigate = QPushButton("Investigate (read-only)")
        self.investigate.clicked.connect(self._investigate)
        self.copy = QPushButton("Copy diagnostic report")
        self.copy.clicked.connect(window.copy_report)
        for b in (self.use, self.stop, self.investigate, self.copy):
            actions.addWidget(b)
        actions.addStretch(1)
        self.layout_.addLayout(actions)
        self.why = label("", "Muted")
        self.add(self.why)

        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        self.details.setMinimumHeight(190)
        self.add(self.details, 2)
        core.networkScanning.connect(self._network_scanning)
        core.investigationFinished.connect(self._investigated)

    def _network_scanning(self, busy: bool) -> None:
        self.net.setEnabled(not busy)
        self.net.setText("Scanning network…" if busy else "Scan network for controllers")

    def _add_host(self) -> None:
        host, ok = QInputDialog.getText(self, "Add network address",
                                        "IP address or name of a WLED controller\n(for example 192.168.1.50):")
        host = host.strip()
        if not ok or not host:
            return
        if not valid_host(host):
            QMessageBox.warning(self, "Add network address", "That does not look like an address.")
            return
        self.core.add_network_host(host)

    def _device(self) -> DetectedDevice | None:
        snap = self.core.snapshot
        return snap.by_key(self._selected_key) if snap and self._selected_key else None

    def _selection_changed(self) -> None:
        items = self.tree.selectedItems()
        self._selected_key = items[0].data(0, Qt.ItemDataRole.UserRole) if items else ""
        self._show_details()

    def _show_details(self) -> None:
        device = self._device()
        pad = self.core.mousepad
        chosen = bool(device and pad and pad["match_id"] == device.match_id)
        if device is None:
            self.details.setPlainText("Select a device to see what the computer knows about it.")
            self.use.setEnabled(False)
            self.investigate.setEnabled(False)
            self.why.setText("")
        else:
            inv = self.core.last_investigation
            if inv is not None and inv.device_key == device.key:
                self.details.setPlainText(inv.text())
            else:
                self.details.setPlainText("\n".join(diagnostics.describe_device(device)))
            ok, reason = self.core.can_choose(device)
            self.use.setEnabled(ok and not chosen)
            self.investigate.setEnabled(True)
            self.why.setText("This is the device currently used for lighting." if chosen else
                             ("" if ok else "Cannot be used for lighting: " + reason))
        self.stop.setEnabled(pad is not None)

    def _use(self) -> None:
        device = self._device()
        if device is None:
            return
        if device.protected and device.protocol == "hid-lamparray":
            answer = QMessageBox.question(
                self, "Use for lighting",
                f"{device.name} is also a {', '.join(k for k in device.kinds if k in ('Keyboard', 'Mouse')) or 'another kind of device'}. "
                "Only its lighting interface will be used. Continue?")
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.core.choose_device(device)
        except ValueError as exc:
            QMessageBox.warning(self, "Use for lighting", str(exc))

    def _investigate(self) -> None:
        device = self._device()
        if device is None:
            return
        self.investigate.setEnabled(False)
        self.investigate.setText("Investigating…")
        self.core.investigate(device)

    def _investigated(self, result, error) -> None:
        self.investigate.setText("Investigate (read-only)")
        self.investigate.setEnabled(self._device() is not None)
        if error is not None:
            QMessageBox.warning(self, "Investigate", f"The investigation stopped: {error}")
        self._show_details()

    def refresh(self) -> None:
        snap = self.core.snapshot
        pad = self.core.mousepad
        self.tree.blockSignals(True)
        self.tree.clear()
        if snap is not None:
            for d in snap.devices:
                chosen = bool(pad and pad["match_id"] == d.match_id)
                name = d.name + ("  ★ in use" if chosen else "") + ("  (built in)" if d.built_in else "")
                item = QTreeWidgetItem([
                    name, d.manufacturer or "—", d.id_text, d.bus_label, "Yes",
                    diagnostics.SUPPORT_LABELS.get(d.support, d.support)])
                item.setData(0, Qt.ItemDataRole.UserRole, d.key)
                item.setToolTip(0, ", ".join(d.kinds))
                item.setToolTip(5, d.support_reason)
                color = {"supported": theme.GOOD, "candidate": theme.WARN,
                         "unknown-protocol": theme.WARN}.get(d.support, theme.MUTED)
                item.setForeground(5, QColor(color))
                self.tree.addTopLevelItem(item)
                if d.key == self._selected_key:
                    item.setSelected(True)
            for i in range(len(self.COLUMNS)):
                self.tree.resizeColumnToContents(i)
            notes = ("  ·  " + "; ".join(snap.notes)) if snap.notes else ""
            net = "" if snap.network_scanned else "  ·  network not scanned yet"
            self.count.setText(f"{len(snap.devices)} device(s){net}{notes}")
        else:
            self.count.setText("Scanning…")
        self.tree.blockSignals(False)
        self._show_details()


# ---------------------------------------------------------------------------
# Profiles
# ---------------------------------------------------------------------------

class ProfilesPage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Profiles", "Save looks you like and bring them back with one click.", core)
        row = QHBoxLayout()
        row.setSpacing(16)
        self.list = QListWidget()
        self.list.setMinimumHeight(260)
        self.list.itemSelectionChanged.connect(self._selected)
        self.list.itemDoubleClicked.connect(lambda _i: self._load())
        row.addWidget(self.list, 2)
        side = Card("Selected profile")
        self.info = label("Nothing selected.", "Muted")
        side.add(self.info)
        side.body.addStretch(1)
        self.load_b = QPushButton("Load")
        self.load_b.setObjectName("Primary")
        self.rename_b = QPushButton("Rename…")
        self.delete_b = QPushButton("Delete")
        self.load_b.clicked.connect(self._load)
        self.rename_b.clicked.connect(self._rename)
        self.delete_b.clicked.connect(self._delete)
        for b in (self.load_b, self.rename_b, self.delete_b):
            side.add(b)
        row.addWidget(side, 1)
        self.layout_.addLayout(row, 1)
        bottom = QHBoxLayout()
        save = QPushButton("Save current look as a profile…")
        save.setObjectName("Primary")
        save.clicked.connect(self._save)
        bottom.addWidget(save)
        bottom.addStretch(1)
        self.restore = QCheckBox("Restore my last lighting automatically when the app starts")
        self.restore.setChecked(bool(core.settings.get("restore_on_start")))
        self.restore.toggled.connect(lambda v: core.settings.set("restore_on_start", bool(v)))
        bottom.addWidget(self.restore)
        self.layout_.addLayout(bottom)
        self.current = label("", "Muted")
        self.add(self.current)

    def _name(self) -> str | None:
        items = self.list.selectedItems()
        return items[0].data(Qt.ItemDataRole.UserRole) if items else None

    def _selected(self) -> None:
        name = self._name()
        for b in (self.load_b, self.rename_b, self.delete_b):
            b.setEnabled(name is not None)
        if name is None:
            self.info.setText("Nothing selected.")
            return
        s = self.core.profiles.get(name).state
        info = EFFECTS[s.effect]
        lines = [name, "", f"Effect: {info.name}"]
        if info.uses_color:
            lines.append(f"Colour: {to_hex(s.color)}")
        if info.uses_colors:
            lines.append("Colours: " + ", ".join(to_hex(c) for c in s.colors))
        lines.append(f"Brightness: {s.brightness}%")
        if info.animated:
            lines.append(f"Speed: {s.speed}")
        self.info.setText("\n".join(lines))

    def _save(self) -> None:
        name, ok = QInputDialog.getText(self, "Save profile", "Name for this look:",
                                        text=self.core.profile_name or "")
        if not ok:
            return
        try:
            overwrite = False
            if self.core.profiles.exists(name.strip()):
                answer = QMessageBox.question(self, "Save profile",
                                              f"Replace the existing profile “{name.strip()}”?")
                if answer != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True
            self.core.save_profile(name, overwrite)
        except ProfileError as exc:
            QMessageBox.warning(self, "Save profile", str(exc))
        self.refresh()

    def _load(self) -> None:
        name = self._name()
        if name:
            self.core.load_profile(name)
            self.refresh()

    def _rename(self) -> None:
        name = self._name()
        if not name:
            return
        new, ok = QInputDialog.getText(self, "Rename profile", "New name:", text=name)
        if not ok:
            return
        try:
            self.core.profiles.rename(name, new)
            if self.core.profile_name == name:
                self.core.profile_name = new.strip()
        except ProfileError as exc:
            QMessageBox.warning(self, "Rename profile", str(exc))
        self.refresh()

    def _delete(self) -> None:
        name = self._name()
        if not name:
            return
        answer = QMessageBox.question(self, "Delete profile", f"Delete the profile “{name}”?")
        if answer == QMessageBox.StandardButton.Yes:
            self.core.profiles.delete(name)
            if self.core.profile_name == name:
                self.core.profile_name = None
            self.refresh()

    def refresh(self) -> None:
        selected = self._name()
        self.list.blockSignals(True)
        self.list.clear()
        for name in self.core.profiles.names():
            text = name + ("   (current)" if name == self.core.profile_name else "")
            self.list.addItem(text)
            item = self.list.item(self.list.count() - 1)
            item.setData(Qt.ItemDataRole.UserRole, name)
            if name == selected:
                item.setSelected(True)
        self.list.blockSignals(False)
        self._selected()
        last = self.core.profiles.last
        if last is None:
            self.current.setText("No look has been saved from a previous session yet.")
        else:
            self.current.setText(
                "Last session: " + EFFECTS[last.state.effect].name
                + (f" from profile “{last.profile}”" if last.profile else "")
                + (". It was accepted by the lighting device." if last.applied else
                   ". It was not sent to any device (none was connected)."))


# ---------------------------------------------------------------------------
# Hardware setup (add-on controller)
# ---------------------------------------------------------------------------

HARDWARE_INTRO = (
    "Many RGB mouse pads have no computer-controllable chip inside: a button on the pad picks the "
    "colours and the USB cable only delivers power. No program can change that. What does work is "
    "putting a small controller board between USB and the pad's LEDs. This app talks to the board, "
    "and the board drives the lights.")

HARDWARE_SAFETY = (
    "• Unplug the mouse pad before opening it or touching any wiring.\n"
    "• You will be disconnecting the pad's original controller. That cannot be undone and ends any warranty.\n"
    "• Never connect LED wires you have not identified straight to USB power.\n"
    "• This guide covers 5 volt LEDs only. If your measurement is not about 5 V, stop.\n"
    "• A USB 2.0 port supplies at most 500 mA. The board and this app both hold addressable LEDs to about 400 mA.\n"
    "• If you are not comfortable soldering, ask someone who is, or choose a mouse pad that is sold with PC software.")

HARDWARE_INVESTIGATE = (
    "Seven questions decide whether, and how, your mouse pad's lights can be controlled from the "
    "computer. This program answers what it can by watching what the computer sees. The rest can "
    "only be answered by looking at the pad and measuring it, so fill in below what you find. "
    "Nothing is assumed: whatever has not been established stays “Not determined”.")

HARDWARE_LOOK = (
    "How to look and measure\n"
    "• Button and colours: watch the pad while pressing its button through every mode.\n"
    "• Connections: unplug the pad, open its small control box and read the markings where the "
    "wires to the lights meet its circuit board.\n"
    "• Voltage: with the pad plugged in and lit on its brightest white, a multimeter between the "
    "lights' plus and ground.\n"
    "• Current: a USB power meter plugged in between the pad and the computer, on brightest white.")

HARDWARE_DESIGN_INTRO = (
    "The controller is a Raspberry Pi Pico. It plugs into the computer with its own USB cable, "
    "this app sends it colours, brightness, speed and effects, and it drives the pad's lights and "
    "reports back that it is connected and what it is doing. The pad's original controller is "
    "bypassed: it cannot be talked to, so it is disconnected from the lights. There are two "
    "designs, because the wiring depends on which kind of LEDs the investigation finds.")

HARDWARE_LEVEL_NOTE = (
    "Without the level shifter the Pico's 3.3 V data signal often works on a short run of LEDs, "
    "but it is below what these LEDs are specified for, so flicker or wrong colours are possible.")

STATUS_STYLE = {hardware_investigation.KNOWN: "Good", hardware_investigation.LIKELY: "Warn",
                hardware_investigation.UNKNOWN: "Muted"}

HARDWARE_WIFI = (
    "WI-FI ALTERNATIVE\n"
    "An ESP32 board running the free WLED firmware does the same job over your home network "
    "instead of a USB data cable. Install WLED from install.wled.me using Chrome or Edge, wire the "
    "LEDs as the WLED documentation shows, join it to your Wi-Fi, then use Devices → “Scan network "
    "for controllers”. No firmware from this app is needed for that route.")

HARDWARE_FIRMWARE = (
    "1. Put CircuitPython on the Pico: hold its BOOTSEL button while plugging it into the computer. "
    "A drive called RPI-RP2 appears. Download the CircuitPython .uf2 file for “Raspberry Pi Pico” "
    "from circuitpython.org/downloads and copy it onto that drive. The board restarts and a drive "
    "called CIRCUITPY appears.\n"
    "2. Click the button below. It copies the controller program onto the CIRCUITPY drive.")


class HardwarePage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Hardware Setup", "Investigate what is inside your mouse pad, and add a "
                         "controller this app can drive if it needs one.", core)
        self.window_ = window
        self._loading = False
        self._report: hardware_investigation.Report | None = None
        self._design_from_report = ""

        def mono(lab: QLabel) -> QLabel:
            font = lab.font()
            font.setFamilies(["Cascadia Mono", "Consolas", "DejaVu Sans Mono", "monospace"])
            font.setPointSizeF(9)
            lab.setFont(font)
            return lab

        def text_card(title: str, body: str) -> Card:
            card = Card(title)
            card.add(label(body))
            return card

        self.status_banner = label("", "Banner")
        self.add(self.status_banner)
        self.add(text_card("Why extra hardware may be needed", HARDWARE_INTRO))

        # -- Step 1: the investigation ------------------------------------------------
        inv = Card("Step 1 · Hardware investigation report")
        inv.add(label(HARDWARE_INVESTIGATE))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)

        def combo(choices: dict[str, str]) -> QComboBox:
            box = QComboBox()
            for key, text in choices.items():
                box.addItem(text, key)
            box.setMinimumWidth(470)
            box.currentIndexChanged.connect(self._observed)
            return box

        self.obs_button = combo(hardware_investigation.BUTTON)
        self.obs_colours = combo(hardware_investigation.COLOURS_AT_ONCE)
        self.obs_connections = combo(hardware_investigation.CONNECTIONS)
        self.obs_volts = QDoubleSpinBox()
        self.obs_volts.setRange(0.0, 60.0)
        self.obs_volts.setDecimals(2)
        self.obs_volts.setSingleStep(0.1)
        self.obs_volts.setSuffix(" V")
        self.obs_volts.setSpecialValueText("Not measured")
        self.obs_ma = QSpinBox()
        self.obs_ma.setRange(0, 5000)
        self.obs_ma.setSingleStep(10)
        self.obs_ma.setSuffix(" mA")
        self.obs_ma.setSpecialValueText("Not measured")
        for spin in (self.obs_volts, self.obs_ma):
            spin.setKeyboardTracking(False)
            spin.setMinimumWidth(150)
            spin.valueChanged.connect(self._observed)
        rows = (("Is there a button that changes the colours?", self.obs_button),
                ("Does it ever show several colours at once?", self.obs_colours),
                ("Inside the control box, the lights connect with:", self.obs_connections),
                ("Voltage across the lights (brightest white):", self.obs_volts),
                ("Current the pad draws (brightest white):", self.obs_ma))
        for row, (text, widget) in enumerate(rows):
            grid.addWidget(QLabel(text), row, 0)
            grid.addWidget(widget, row, 1, Qt.AlignmentFlag.AlignLeft)
        inv.body.addLayout(grid)
        inv.add(label(HARDWARE_LOOK, "Muted"))

        self.finding_rows: list[tuple[QLabel, QLabel, QLabel]] = []
        for _ in range(7):
            question = label("", "Step")
            answer = label("")
            basis = label("", "Muted")
            for lab in (question, answer, basis):
                inv.add(lab)
            basis.setContentsMargins(0, 0, 0, 6)
            self.finding_rows.append((question, answer, basis))
        self.conclusion = label("", "Banner")
        inv.add(self.conclusion)
        self.still_needed = label("", "Muted")
        inv.add(self.still_needed)
        buttons = QHBoxLayout()
        self.search_button = QPushButton("Find my mouse pad")
        self.search_button.setObjectName("Primary")
        self.search_button.clicked.connect(window.find_mousepad)
        self.replug_button = QPushButton("Run the unplug test")
        self.replug_button.clicked.connect(window.run_replug_test)
        copy = QPushButton("Copy report")
        copy.clicked.connect(self._copy_report)
        save = QPushButton("Save report…")
        save.clicked.connect(self._save_report)
        for b in (self.search_button, self.replug_button, copy, save):
            buttons.addWidget(b)
        buttons.addStretch(1)
        inv.body.addLayout(buttons)
        self.add(inv)

        self.add(text_card("Before you wire anything", HARDWARE_SAFETY))

        # -- Step 2: the controller design ------------------------------------------------
        design = Card("Step 2 · The controller: design, parts and wiring")
        design.add(label(HARDWARE_DESIGN_INTRO))
        self.design_note = label("", "Banner")
        design.add(self.design_note)
        pick = QHBoxLayout()
        self.design_group = QButtonGroup(self)
        self.design_buttons: dict[str, QPushButton] = {}
        for key, text in (("addressable", "Design A · addressable LEDs (3 wires)"),
                          ("rgb", "Design B · RGB with shared + (4 wires)")):
            b = QPushButton(text)
            b.setObjectName("Effect")
            b.setCheckable(True)
            b.clicked.connect(lambda _checked=False, k=key: self._show_design(k))
            self.design_group.addButton(b)
            self.design_buttons[key] = b
            pick.addWidget(b)
        pick.addStretch(1)
        design.body.addLayout(pick)
        self.diagram = WiringDiagram("addressable")
        design.add(self.diagram)
        self.parts_label = label("")
        self.connections_label = mono(label("", "Step"))
        self.specs_label = label("", "Muted")
        design.add(label("WHAT TO BUY", "CardTitle"))
        design.add(self.parts_label)
        design.add(label("CONNECTIONS", "CardTitle"))
        design.add(self.connections_label)
        design.add(label("ELECTRICAL SPECIFICATIONS", "CardTitle"))
        design.add(self.specs_label)
        design.add(label("CONNECTING IT SAFELY", "CardTitle"))
        design.add(label("\n".join(f"{n}. {step}" for n, step in
                                   enumerate(hardware_investigation.SAFE_CONNECTION_STEPS, 1))))
        design.add(label(HARDWARE_WIFI, "Muted"))
        self.add(design)
        self._show_design("addressable")

        fw = Card("Step 3 · Put the controller program on the board")
        fw.add(label(HARDWARE_FIRMWARE))
        row = QHBoxLayout()
        self.install = QPushButton("Install controller program")
        self.install.setObjectName("Primary")
        self.install.clicked.connect(self._install)
        row.addWidget(self.install)
        self.drive_label = label("", "Muted")
        row.addWidget(self.drive_label, 1)
        fw.body.addLayout(row)
        self.add(fw)

        cfg = Card("Step 4 · Tell the board what is connected")
        self.board_label = label("", "Muted")
        cfg.add(self.board_label)
        form = QHBoxLayout()
        self.led_type = QComboBox()
        self.led_type.addItem("Addressable LEDs (3 wires)", "ws2812")
        self.led_type.addItem("Non-addressable RGB (4 wires)", "pwm")
        self.led_type.currentIndexChanged.connect(self._type_changed)
        self.count = QSpinBox()
        self.count.setRange(1, 300)
        self.count.setValue(30)
        self.order = QComboBox()
        self.order.addItems(list(external_controller.COLOR_ORDERS))
        form.addWidget(QLabel("LED type"))
        form.addWidget(self.led_type)
        self.count_label = QLabel("Number of LEDs")
        form.addWidget(self.count_label)
        form.addWidget(self.count)
        self.order_label = QLabel("Colour order")
        form.addWidget(self.order_label)
        form.addWidget(self.order)
        form.addStretch(1)
        cfg.body.addLayout(form)
        row2 = QHBoxLayout()
        self.use_board = QPushButton("Use this board for lighting")
        self.use_board.clicked.connect(self._use_board)
        self.apply = QPushButton("Apply to board")
        self.apply.setObjectName("Primary")
        self.apply.clicked.connect(self._apply)
        row2.addWidget(self.use_board)
        row2.addWidget(self.apply)
        row2.addStretch(1)
        cfg.body.addLayout(row2)
        self.apply_result = label("", "Muted")
        cfg.add(self.apply_result)
        cfg.add(label("If red and green come out swapped in the colour check, change the colour "
                      "order (most strips are GRB) and apply again.", "Muted"))
        self.add(cfg)

        check = Card("Step 5 · Check it for real")
        check.add(label("The board answering is not the same as the LEDs lighting up. Run the "
                        "colour check so the result is confirmed by what you actually see."))
        go = QPushButton("Open Diagnostics")
        go.clicked.connect(lambda: window.show_page("diagnostics"))
        check.add(go)
        self.add(check)
        self.layout_.addStretch(1)
        core.operationFinished.connect(self._operation_finished)
        self._drive_timer = QTimer(self)
        self._drive_timer.setInterval(3000)
        self._drive_timer.timeout.connect(self._update_drives)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_drives()
        self._drive_timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._drive_timer.stop()

    # -- the investigation ----------------------------------------------------------------
    def _observed(self, *_args) -> None:
        if self._loading:
            return
        self.core.set_observations(hardware_investigation.Observations(
            button=self.obs_button.currentData(), colours_at_once=self.obs_colours.currentData(),
            connections=self.obs_connections.currentData(), volts=round(self.obs_volts.value(), 2),
            milliamps=self.obs_ma.value()))
        self._refresh_report()

    def _load_observations(self) -> None:
        obs = self.core.observations
        self._loading = True
        try:
            for box, value in ((self.obs_button, obs.button), (self.obs_colours, obs.colours_at_once),
                               (self.obs_connections, obs.connections)):
                index = box.findData(value)
                if index >= 0 and index != box.currentIndex() and not box.view().isVisible():
                    box.setCurrentIndex(index)
            if not self.obs_volts.hasFocus() and abs(self.obs_volts.value() - obs.volts) > 0.004:
                self.obs_volts.setValue(obs.volts)
            if not self.obs_ma.hasFocus() and self.obs_ma.value() != obs.milliamps:
                self.obs_ma.setValue(obs.milliamps)
        finally:
            self._loading = False

    def _refresh_report(self) -> None:
        report = self.core.hardware_report()
        self._report = report
        for (question, answer, basis), finding in zip(self.finding_rows, report.findings):
            question.setText(f"{finding.number}.  {finding.question}")
            answer.setText(finding.answer)
            basis.setText(finding.basis + (f"  ·  To settle it: {finding.next_step}"
                                           if finding.next_step else ""))
            restyle(basis, STATUS_STYLE[finding.status])
        self.conclusion.setText("Conclusion: " + report.conclusion)
        restyle(self.conclusion, "BannerGood" if report.design in ("addressable", "rgb", "none-needed")
                else "Banner")
        self.still_needed.setVisible(bool(report.still_needed))
        self.still_needed.setText("Still needed before anything is wired:\n"
                                  + "\n".join(f"• {item}" for item in report.still_needed))
        if report.design in hardware_investigation.DESIGNS:
            which = "A" if report.design == "addressable" else "B"
            self.design_note.setText(f"The investigation points to Design {which}. It stays a design on "
                                     "paper until the colour check shows your real lights following it.")
            restyle(self.design_note, "BannerGood")
            if self._design_from_report != report.design:
                self._show_design(report.design)
        elif report.design == "none-needed":
            self.design_note.setText("The investigation shows your pad can be controlled directly, "
                                     "so no controller needs to be built.")
            restyle(self.design_note, "BannerGood")
        elif report.design == "unsupported":
            self.design_note.setText("The investigation shows that neither design below fits your pad "
                                     "as it is. Do not build or connect them for this pad.")
            restyle(self.design_note, "Banner")
        else:
            self.design_note.setText("Which design applies is not decided yet, because the "
                                     "investigation above is not complete. Both are shown so you can "
                                     "see what is involved. Do not buy parts or wire anything until "
                                     "it is: some pads cannot take either design.")
            restyle(self.design_note, "Banner")
        self._design_from_report = report.design

    def _show_design(self, key: str) -> None:
        design = hardware_investigation.DESIGNS[key]
        self.design_buttons[key].setChecked(True)
        self.diagram.set_design(key)
        self.parts_label.setText("\n".join(
            f"• {part.quantity} × {part.name}: {part.purpose}"
            + ("" if part.required else " (recommended, not essential)") for part in design.parts))
        width = max(len(source) for source, _ in design.connections)
        self.connections_label.setText("\n".join(f"{source.ljust(width)}  →  {target}"
                                                 for source, target in design.connections))
        specs = [f"• {line}" for line in design.specifications]
        if key == "addressable":
            specs.append("• " + HARDWARE_LEVEL_NOTE)
        self.specs_label.setText("\n".join(specs))

    def _copy_report(self) -> None:
        QGuiApplication.clipboard().setText(self.core.hardware_report().text())
        self.window_.statusBar().showMessage("Hardware investigation report copied.", 4000)

    def _save_report(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Save the hardware investigation report",
                                              "mouse-pad-hardware-report.txt", "Text files (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(self.core.hardware_report().text() + "\n")
        except OSError as exc:
            QMessageBox.warning(self, "Save report", f"Could not save the report: {exc}")
            return
        self.window_.statusBar().showMessage(f"Report saved to {path}", 6000)

    def _type_changed(self) -> None:
        addressable = self.led_type.currentData() == "ws2812"
        for w in (self.count, self.count_label, self.order, self.order_label):
            w.setEnabled(addressable)

    def _update_drives(self) -> None:
        drives = external_controller.find_circuitpython_drives()
        self._drives = drives
        if not drives:
            self.drive_label.setText("No CIRCUITPY drive found. Plug in a board that has CircuitPython on it.")
            self.install.setEnabled(False)
        else:
            done = external_controller.firmware_installed(drives[0])
            self.drive_label.setText(f"Board found at {drives[0]}" +
                                     (": the controller program is already installed." if done else "."))
            self.install.setEnabled(True)
            self.install.setText("Reinstall controller program" if done else "Install controller program")

    def _install(self) -> None:
        drives = getattr(self, "_drives", [])
        if not drives:
            return
        try:
            target = external_controller.install_firmware(drives[0])
        except OSError as exc:      # ControllerError is an OSError too
            QMessageBox.warning(self, "Install controller program", str(exc))
            return
        QMessageBox.information(self, "Install controller program",
                                f"Copied to {target}.\n\nUnplug the board and plug it back in so it "
                                "starts the new program, then continue with Step 4.")
        self._update_drives()
        self.core.rescan()

    def _candidate(self) -> DetectedDevice | None:
        snap = self.core.snapshot
        if snap is None:
            return None
        return next((d for d in snap.devices if d.protocol == "mprgb-serial"), None)

    def _use_board(self) -> None:
        board = self._candidate()
        if board is not None:
            self.core.choose_device(board)

    def _apply(self) -> None:
        self.apply.setEnabled(False)
        self.core.engine.configure_controller(self.led_type.currentData(), self.count.value(),
                                              self.order.currentText())

    def _operation_finished(self, name: str, ok: bool, message: str) -> None:
        if name != "configure":
            return
        self.refresh()
        self.apply_result.setText(message + " Now run the colour check in Diagnostics." if ok
                                  else "The board refused the settings: " + message)
        restyle(self.apply_result, "Good" if ok else "Bad")

    def refresh(self) -> None:
        core = self.core
        s = core.status
        board = self._candidate()
        is_board = s.connected and s.protocol == "mprgb-serial"
        if is_board:
            self.board_label.setText("\n".join(s.facts) or f"Connected to {s.label}.")
        elif board is not None:
            self.board_label.setText(f"A microcontroller board was found: {board.name} "
                                     f"({board.ports[0].device if board.ports else 'no port'}). "
                                     "Click “Use this board for lighting” to connect to it.")
        else:
            self.board_label.setText("No controller board is connected yet.")
        self.use_board.setEnabled(board is not None and not is_board)
        self.apply.setEnabled(is_board)
        self._type_changed()
        replug = core.settings.get("replug_result")
        if is_board and s.state == "connected":
            self.status_banner.setText("An add-on controller is connected and set up.")
            restyle(self.status_banner, "BannerGood")
        elif isinstance(replug, dict) and replug.get("verdict") == "power-only":
            self.status_banner.setText("Your mouse pad tested as power-only, so this page applies to you.")
            restyle(self.status_banner, "Banner")
        else:
            self.status_banner.setText("Start with Step 1. The controller in the later steps is only "
                                       "needed if the investigation shows that your mouse pad takes "
                                       "power from USB and nothing else.")
            restyle(self.status_banner, "Banner")
        self._load_observations()
        self._refresh_report()


# ---------------------------------------------------------------------------
# Diagnostics
# ---------------------------------------------------------------------------

PHYSICAL_QUESTIONS = {
    "brightness": "Move the Brightness slider between 100% and about 20%.\n\n"
                  "Did the mouse pad's lights get clearly dimmer and brighter with it?",
    "effects": "Choose Breathing or Rainbow cycle in Lighting Studio.\n\n"
               "Do the mouse pad's lights change the same way the on-screen preview does?",
    "reconnect": "Unplug the lighting device, wait for the “disconnected” notice, then plug it back in.\n\n"
                 "Did the lights return to your chosen look by themselves?",
    "shutdown": "Quit the app completely (tray icon → Quit), look at the mouse pad, then reopen the app.\n\n"
                "While the app was closed, did the lights behave sensibly (kept the last colour or "
                "went back to the device's own lighting, without flickering or freezing mid-change)?",
    "restart": "After reopening the app, without touching anything:\n\n"
               "Did the lights return to the look you had before?",
}

STATE_TEXT = {"not-run": "Not tested", "pass": "Passed", "fail": "Failed",
              "unverified": "Not confirmed", "verified": "Confirmed by you", "failed": "Did not work",
              "n/a": "—"}


class ColorCheckDialog(QDialog):
    """Shows random colours on the hardware and asks what the person really sees."""

    def __init__(self, core: AppCore, parent: QWidget):
        super().__init__(parent)
        self.core = core
        self.setWindowTitle("Colour check")
        self.setMinimumWidth(460)
        self.challenge = diagnostics.ColorChallenge()
        layout = QVBoxLayout(self)
        layout.setSpacing(14)
        self.head = label("", "Big")
        self.body = label("Look at the mouse pad itself, not at the screen. The colour being sent "
                          "is deliberately not shown here.")
        layout.addWidget(self.head)
        layout.addWidget(self.body)
        grid = QGridLayout()
        self.buttons: list[QPushButton] = []
        for i, choice in enumerate(self.challenge.choices()):
            b = QPushButton(choice)
            b.clicked.connect(lambda _=False, c=choice: self._answer(c))
            if choice == diagnostics.NO_CHANGE:
                grid.addWidget(b, 3, 0, 1, 3)
            else:
                grid.addWidget(b, i // 3, i % 3)
            self.buttons.append(b)
        layout.addLayout(grid)
        self.result = label("", "Muted")
        layout.addWidget(self.result)
        self.close_b = QPushButton("Close")
        self.close_b.clicked.connect(self.accept)
        self.close_b.hide()
        layout.addWidget(self.close_b)
        # Answers are locked for a moment so the lights have time to change first.
        self._unlock = QTimer(self)
        self._unlock.setSingleShot(True)
        self._unlock.setInterval(900)
        self._unlock.timeout.connect(lambda: [b.setEnabled(True) for b in self.buttons])
        self._show_round()

    def _show_round(self) -> None:
        _name, rgb = self.challenge.current()
        self.core.set_override(LightingState(effect="static", color=rgb, brightness=100))
        self.head.setText(f"Round {self.challenge.round_number} of {len(self.challenge.sequence)}: "
                          "what colour are the lights right now?")
        for b in self.buttons:
            b.setEnabled(False)
        self._unlock.start()

    def _answer(self, choice: str) -> None:
        self.challenge.answer(choice)
        if not self.challenge.finished:
            self._show_round()
            return
        self.core.set_override(None)
        passed = self.challenge.passed
        self.core.record_physical("color", passed, self.challenge.summary())
        for b in self.buttons:
            b.hide()
        self.head.setText("Confirmed: the lights follow the app." if passed
                          else "Not confirmed: what you saw did not match what was sent.")
        self.body.setText(self.challenge.summary().capitalize() + ".")
        self.result.setText("" if passed else
                            "If the colours were consistently swapped (for example red and green), "
                            "the colour order setting is wrong. If nothing changed at all, the "
                            "commands are not reaching the LEDs.")
        self.close_b.show()

    def reject(self) -> None:
        self.core.set_override(None)
        super().reject()


class DiagnosticsPage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Diagnostics", "What has been tested, and what you have confirmed with "
                         "your own eyes.", core)
        self.window_ = window
        card = Card("Verification for the lighting device")
        self.device_label = label("", "Muted")
        card.add(self.device_label)
        self.table = QTreeWidget()
        self.table.setColumnCount(4)
        self.table.setHeaderLabels(["Feature", "Program observed", "Seen on the real LEDs", "Detail"])
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(410)
        for column, width in enumerate((230, 150, 190)):
            self.table.setColumnWidth(column, width)
        self.table.itemSelectionChanged.connect(self._selection)
        card.add(self.table, 1)
        row = QHBoxLayout()
        self.color_check = QPushButton("Run colour check")
        self.color_check.setObjectName("Primary")
        self.color_check.clicked.connect(self._color_check)
        self.confirm = QPushButton("I checked the selected item by eye…")
        self.confirm.clicked.connect(self._confirm)
        row.addWidget(self.color_check)
        row.addWidget(self.confirm)
        row.addStretch(1)
        card.body.addLayout(row)
        card.add(label("“Program observed” means the device accepted the command. That is never "
                       "counted as proof that the lights changed; only your confirmation is.", "Muted"))
        self.add(card, 2)

        sys_card = Card("System and report")
        self.system = label("\n".join(diagnostics.system_summary()), "Muted")
        sys_card.add(self.system)
        row2 = QHBoxLayout()
        copy = QPushButton("Copy full diagnostic report")
        copy.clicked.connect(window.copy_report)
        folder = QPushButton("Open data folder")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(app_settings.data_dir()))))
        row2.addWidget(copy)
        row2.addWidget(folder)
        row2.addStretch(1)
        sys_card.body.addLayout(row2)
        self.add(sys_card)

        log_card = Card("Recent activity")
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(150)
        log_card.add(self.log)
        self.add(log_card, 1)

    def _selected_feature(self) -> str | None:
        items = self.table.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def _selection(self) -> None:
        feature = self._selected_feature()
        self.confirm.setEnabled(bool(self.core.mousepad) and feature in PHYSICAL_QUESTIONS)

    def _color_check(self) -> None:
        ColorCheckDialog(self.core, self).exec()
        self.refresh()

    def _confirm(self) -> None:
        feature = self._selected_feature()
        if feature not in PHYSICAL_QUESTIONS:
            return
        box = QMessageBox(self)
        box.setWindowTitle("Confirm by eye")
        box.setText(PHYSICAL_QUESTIONS[feature])
        yes = box.addButton("Yes, I saw it", QMessageBox.ButtonRole.YesRole)
        no = box.addButton("No, it did not", QMessageBox.ButtonRole.NoRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is yes:
            self.core.record_physical(feature, True, "Confirmed by the user.")
        elif box.clickedButton() is no:
            self.core.record_physical(feature, False, "The user reported it did not work.")
        self.refresh()

    def refresh(self) -> None:
        core = self.core
        pad = core.mousepad
        selected = self._selected_feature()
        self.table.blockSignals(True)
        self.table.clear()
        if pad:
            self.device_label.setText(f"{pad.get('name')} · {protocol_name(core, pad.get('protocol'))}")
            rows = core.verification_rows()
        else:
            self.device_label.setText("No lighting device has been chosen, so nothing has been "
                                      "tested. Nothing on this page is ever marked as working "
                                      "without a real device answering.")
            rows = [(text, "not-run", "unverified" if physical else "n/a", "")
                    for _key, text, physical in FEATURES]
        for (key, _label, _phys), (text, software, physical, detail) in zip(FEATURES, rows):
            item = QTreeWidgetItem([text, STATE_TEXT.get(software, software),
                                    STATE_TEXT.get(physical, physical), detail])
            item.setData(0, Qt.ItemDataRole.UserRole, key)
            item.setForeground(1, QColor({"pass": theme.GOOD, "fail": theme.BAD}.get(software, theme.MUTED)))
            item.setForeground(2, QColor({"verified": theme.GOOD, "failed": theme.BAD}.get(physical, theme.MUTED)))
            item.setToolTip(3, detail)
            self.table.addTopLevelItem(item)
            if key == selected:
                item.setSelected(True)
        self.table.blockSignals(False)
        self.color_check.setEnabled(core.status.state == "connected")
        self._selection()
        text = "\n".join(app_settings.memory_log.lines)
        if text != self.log.toPlainText():
            self.log.setPlainText(text)
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

class SettingsPage(Page):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__("Settings", "", core)
        self.window_ = window
        look = Card("Accent colour")
        row = QHBoxLayout()
        self.accents: list[Swatch] = []
        for c in theme.ACCENT_PRESETS:
            sw = Swatch(to_rgb(QColor(c)), 34)
            sw.clicked.connect(lambda _=False, c=c: window.set_accent(c))
            self.accents.append(sw)
            row.addWidget(sw)
        custom = QPushButton("Custom…")
        custom.clicked.connect(self._custom_accent)
        row.addWidget(custom)
        row.addStretch(1)
        look.body.addLayout(row)
        self.add(look)

        start = Card("Starting and closing")
        self.autostart = QCheckBox("Start with Windows")
        self.autostart.setChecked(app_settings.autostart_enabled())
        self.autostart.setEnabled(app_settings.autostart_supported())
        self.autostart.toggled.connect(self._autostart)
        start.add(self.autostart)
        if not app_settings.autostart_supported():
            start.add(label("Available on Windows only.", "Muted"))
        self.checks: dict[str, QCheckBox] = {}
        for key, text in (
            ("auto_find", "Find my mouse pad and connect to it automatically"),
            ("start_minimized", "Start minimised to the notification area"),
            ("minimize_to_tray", "Keep running in the notification area when the window is closed"),
            ("notify_disconnect", "Tell me when the lighting device disconnects"),
            ("restore_on_start", "Restore my last lighting when the app starts"),
            ("keep_on_board", "Save my lighting on the add-on controller board, so it returns "
                              "whenever the board gets power (takes effect at the next connection)"),
            ("scan_network_on_start", "Look for network lighting controllers when the app starts"),
        ):
            cb = QCheckBox(text)
            cb.setChecked(bool(core.settings.get(key)))
            cb.toggled.connect(lambda v, k=key: core.settings.set(k, bool(v)))
            self.checks[key] = cb
            start.add(cb)
        self.add(start)

        power = Card("USB power limit for the add-on controller")
        prow = QHBoxLayout()
        self.limit = QSpinBox()
        self.limit.setRange(100, 450)
        self.limit.setSingleStep(25)
        self.limit.setSuffix(" mA")
        self.limit.setValue(int(core.settings.get("power_limit_ma")))
        self.limit.valueChanged.connect(lambda v: core.settings.set("power_limit_ma", int(v)))
        prow.addWidget(self.limit)
        prow.addWidget(label("Addressable LEDs are dimmed automatically so their estimated draw "
                             "stays under this. Applies the next time the board connects.", "Muted"), 1)
        power.body.addLayout(prow)
        self.add(power)

        updates = Card("Updates")
        self.update_status = label(f"This is version {VERSION}.", "Muted")
        updates.add(self.update_status)
        urow = QHBoxLayout()
        self.update_check = QPushButton("Check for updates")
        self.update_check.clicked.connect(self._check_update)
        self.update_now = QPushButton("Update now")
        self.update_now.setObjectName("Primary")
        self.update_now.clicked.connect(window.install_update)
        self.update_now.hide()
        urow.addWidget(self.update_check)
        urow.addWidget(self.update_now)
        urow.addStretch(1)
        updates.body.addLayout(urow)
        auto = QCheckBox("Check for a new version when the program starts")
        auto.setChecked(bool(core.settings.get("check_updates_on_start")))
        auto.toggled.connect(lambda v: core.settings.set("check_updates_on_start", bool(v)))
        self.checks["check_updates_on_start"] = auto
        updates.add(auto)
        updates.add(label("A new version is fetched by the program itself, from the project's own "
                          "download folder, and checked before it replaces anything. Nothing is "
                          "installed without your click.", "Muted"))
        if not core.can_update:
            self.update_status.setText(f"This is version {VERSION}. " + core.update_blocker())
            for w in (self.update_check, auto):
                w.setEnabled(False)
        self.layout_.insertWidget(1, updates)        # first on the page, right under the title
        core.updateChecked.connect(self._update_checked)
        core.updateInstalled.connect(self._update_installed)

        about = Card("About")
        about.add(label(f"{APP_NAME} {VERSION}\n"
                        "Controls RGB lighting through open, documented protocols: HID LampArray "
                        "(USB and Bluetooth), WLED (Wi-Fi) and this app's own add-on controller "
                        "board. It does not replace drivers, run background services or need an "
                        "account, and it never sends guessed commands to a device.", "Muted"))
        self.add(about)
        self.layout_.addStretch(1)

    def _check_update(self) -> None:
        if self.core.check_for_update(asked=True):
            self.update_check.setEnabled(False)
            self.update_now.hide()
            self.update_status.setText("Checking for a new version…")
            restyle(self.update_status, "Muted")

    def _update_checked(self, info, problem: str, _asked: bool) -> None:
        self.update_check.setEnabled(self.core.can_update)
        self.update_now.hide()
        if info is None:
            self.update_status.setText(f"This is version {VERSION}. {problem}")
            restyle(self.update_status, "Warn")
        elif not info.newer:
            self.update_status.setText(f"This is version {VERSION}, the newest one.")
            restyle(self.update_status, "Good")
        elif self.core.update_blocker(info):
            self.update_status.setText(f"This is version {VERSION}. " + self.core.update_blocker(info))
            restyle(self.update_status, "Warn")
        else:
            self.update_status.setText(f"This is version {VERSION}. Version {info.version} is "
                                       "available. Updating takes a few seconds and the program "
                                       "restarts by itself.")
            restyle(self.update_status, "Good")
            self.update_now.show()
            self.update_now.setEnabled(True)

    def update_started(self) -> None:
        self.update_check.setEnabled(False)
        self.update_now.setEnabled(False)
        self.update_status.setText("Downloading and installing the new version…")
        restyle(self.update_status, "Muted")

    def _update_installed(self, ok: bool, message: str) -> None:
        self.update_check.setEnabled(self.core.can_update)
        self.update_now.setEnabled(True)
        self.update_status.setText(message + (" Restarting…" if ok else ""))
        restyle(self.update_status, "Good" if ok else "Warn")

    def _custom_accent(self) -> None:
        color = QColorDialog.getColor(QColor(self.core.settings.get("accent")), self, "Accent colour")
        if color.isValid():
            self.window_.set_accent(color.name())

    def _autostart(self, enabled: bool) -> None:
        try:
            self.core.set_autostart(enabled)
        except OSError as exc:
            QMessageBox.warning(self, "Start with Windows", str(exc))
            self.autostart.blockSignals(True)
            self.autostart.setChecked(app_settings.autostart_enabled())
            self.autostart.blockSignals(False)

    def refresh(self) -> None:
        accent = str(self.core.settings.get("accent")).upper()
        for sw, preset in zip(self.accents, theme.ACCENT_PRESETS):
            sw.set_selected(preset.upper() == accent)


# ---------------------------------------------------------------------------
# Find my mouse pad
# ---------------------------------------------------------------------------

class ReplugDialog(QDialog):
    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__(window)
        self.core = core
        self.window_ = window
        self.result_ = None
        self.setWindowTitle("Find my mouse pad")
        self.setMinimumSize(560, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)
        self.step = label("", "CardTitle")
        self.head = label("", "Big")
        self.body = label("")
        self.live = label("", "Muted")
        for w in (self.step, self.head, self.body, self.live):
            layout.addWidget(w)
        layout.addStretch(1)
        row = QHBoxLayout()
        self.secondary = QPushButton("Cancel")
        self.secondary.clicked.connect(self.reject)
        self.primary = QPushButton("Start")
        self.primary.setObjectName("Primary")
        self.primary.clicked.connect(self._next)
        row.addWidget(self.secondary)
        row.addStretch(1)
        self.extra = QPushButton("")
        self.extra.hide()
        row.addWidget(self.extra)
        row.addWidget(self.primary)
        layout.addLayout(row)
        core.replugProgress.connect(self._progress)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(3500)
        self._settle.timeout.connect(self._finish)
        self._recheck = QTimer(self)         # asks again if a scan result goes missing
        self._recheck.setInterval(2500)
        self._recheck.timeout.connect(lambda: self.core.rescan())
        self._stage = "intro"
        self._render()

    def _render(self) -> None:
        if self._stage == "intro":
            self.step.setText("WHAT THIS DOES")
            self.head.setText("Can the computer reach your mouse pad at all?")
            self.body.setText(
                "A mouse pad with its own controller shows up as a device the moment it is plugged "
                "in. One that only takes power changes nothing on the computer. This test watches "
                "the device list while you unplug the pad and plug it back in.\n\n"
                "Make sure the mouse pad is plugged in and lit, then press Start.")
            self.live.setText("")
        elif self._stage == "unplug":
            self.step.setText("STEP 1 OF 2")
            self.head.setText("Unplug the mouse pad's USB cable from the computer")
            self.body.setText("Leave everything else plugged in. When the cable is out, press the button.")
            self.primary.setText("I have unplugged it")
        elif self._stage == "checking":
            self.head.setText("Checking what changed…")
            self.body.setText("Taking a fresh look at the device list now that the cable is out.")
            self.primary.setEnabled(False)
        elif self._stage == "replug":
            self.primary.setEnabled(True)
            self.step.setText("STEP 2 OF 2")
            self.head.setText("Now plug the mouse pad back in")
            self.body.setText("Use the same USB port. When its lights are on again, press the button.")
            self.primary.setText("I have plugged it back in")
        elif self._stage == "waiting":
            self.head.setText("Checking…")
            self.body.setText("Giving Windows a moment to recognise anything that was plugged in.")
            self.primary.setEnabled(False)
        self._progress()

    def _progress(self) -> None:
        test = self.core.replug
        if test is None or self._stage not in ("unplug", "checking", "replug", "waiting"):
            return
        if self._stage == "checking":
            if test.state != test.WAIT_REPLUG:
                return                     # the scan made after the button press is not in yet
            self._recheck.stop()
            self._stage = "replug"
            self._render()
            return
        gone = ", ".join(d.name for d in test.removed.values())
        back = ", ".join([d.name for k, d in test.removed.items() if k in test.returned]
                         + [d.name for d in test.added.values()])
        if self._stage == "unplug":
            self.live.setText(f"The computer noticed something disconnect: {gone}" if gone else
                              "Watching… nothing has disconnected so far.")
        else:
            parts = [f"Disconnected when you unplugged: {gone}." if gone else
                     "Nothing disconnected when you unplugged."]
            parts.append(f"Now connected: {back}." if back else "Watching… nothing has appeared so far.")
            self.live.setText(" ".join(parts))

    def _next(self) -> None:
        if self._stage == "intro":
            if not self.core.replug_start():
                self.live.setText("The first device scan has not finished yet. Try again in a moment.")
                return
            self._stage = "unplug"
        elif self._stage == "unplug":
            self.core.replug_confirm_unplugged()
            self._stage = "checking"
            self._recheck.start()
        elif self._stage == "replug":
            self._stage = "waiting"
            self.core.rescan()
            self._settle.start()
        elif self._stage == "done":
            self.accept()
            return
        self._render()

    def _finish(self) -> None:
        result = self.core.replug_finish()
        self.result_ = result
        self._stage = "done"
        self.step.setText("RESULT")
        self.primary.setEnabled(True)
        self.primary.setText("Close")
        self.secondary.hide()
        self.live.setText("")
        if result is None or result.verdict == "power-only":
            self.head.setText("This mouse pad only takes power from USB")
            self.body.setText(diagnostics.POWER_ONLY_EXPLANATION + "\n\nIf you may have unplugged "
                              "the wrong cable, close this and run the test again.")
            self.extra.setText("Open Hardware Setup")
            self.extra.show()
            self.extra.clicked.connect(lambda: (self.accept(), self.window_.show_page("hardware")))
            return
        best = result.best
        names = ", ".join(f"{d.name} ({d.id_text})" for d in result.devices)
        if best is not None and best.support in ("supported", "candidate"):
            self.head.setText("Found it, and its lighting can be controlled")
            self.body.setText(f"The computer sees: {names}.\n\n{best.support_reason}")
            self.extra.setText("Use it for lighting")
            self.extra.show()
            self.extra.clicked.connect(lambda: (self.core.choose_device(best), self.accept()))
        else:
            self.head.setText("The computer can see it, but cannot control its lights")
            reason = best.support_reason if best is not None else ""
            self.body.setText(f"The computer sees: {names}.\n\n{reason}\n\nUse “Copy diagnostic "
                              "report” on the Devices page and share it to get this exact product "
                              "looked into.")
            self.extra.setText("Open Devices")
            self.extra.show()
            self.extra.clicked.connect(lambda: (self.accept(), self.window_.show_page("devices")))

    def reject(self) -> None:
        self._settle.stop()
        self._recheck.stop()
        if self._stage != "done":
            self.core.replug_cancel()
        super().reject()


class FindDialog(QDialog):
    """Finds the mouse pad without being helped: searches, then says what it found.

    Nothing has to be unplugged.  The unplug test stays available as a double-check,
    because a pad whose cable only carries power is invisible to any search.
    """

    MIN_SEARCH_MS = 900            # long enough to read what is happening
    GIVE_UP_MS = 20000

    def __init__(self, core: AppCore, window: "MainWindow"):
        super().__init__(window)
        self.core = core
        self.window_ = window
        self.setWindowTitle("Find my mouse pad")
        self.setMinimumSize(680, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        self.step = label("", "CardTitle")
        self.head = label("", "Big")
        layout.addWidget(self.step)
        layout.addWidget(self.head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        self.content = QVBoxLayout(inner)
        self.content.setContentsMargins(0, 0, 8, 0)
        self.content.setSpacing(10)
        self.body = label("")
        self.content.addWidget(self.body)
        self.rows = QVBoxLayout()
        self.rows.setSpacing(8)
        self.content.addLayout(self.rows)
        self.note = label("", "Muted")
        self.content.addWidget(self.note)
        self.content.addStretch(1)
        scroll.setWidget(inner)
        layout.addWidget(scroll, 1)

        row = QHBoxLayout()
        self.again = QPushButton("Search again")
        self.again.clicked.connect(lambda: self.search())
        row.addWidget(self.again)
        row.addStretch(1)
        self.extra2 = QPushButton("")
        self.extra1 = QPushButton("")
        self.close_button = QPushButton("Close")
        self.close_button.setObjectName("Primary")
        self.close_button.clicked.connect(self.accept)
        for b in (self.extra2, self.extra1, self.close_button):
            row.addWidget(b)
        layout.addLayout(row)
        self.extra1.clicked.connect(lambda: self._run(self._action1))
        self.extra2.clicked.connect(lambda: self._run(self._action2))
        self._action1 = self._action2 = None
        self.use_buttons: list[QPushButton] = []

        self._stage = "searching"
        self._asked = 0.0
        self._network = False
        self._network_pending = False
        self._began = 0.0
        self._shown = None
        self._reveal = QTimer(self)
        self._reveal.setSingleShot(True)
        self._reveal.timeout.connect(self._show_result)
        self._give_up = QTimer(self)
        self._give_up.setSingleShot(True)
        self._give_up.setInterval(self.GIVE_UP_MS)
        self._give_up.timeout.connect(self._show_result)
        core.snapshotChanged.connect(self._on_snapshot)
        core.networkScanning.connect(self._on_network)
        core.engineChanged.connect(lambda _s: self._refresh_result())
        core.mousepadChanged.connect(self._refresh_result)
        self.search()

    # -- searching -----------------------------------------------------------
    def search(self, network: bool = False) -> None:
        self._stage = "searching"
        self._network = self._network_pending = network
        self._began = time.monotonic()
        self._asked = self.core.search(network=network)
        self._give_up.start()
        self.step.setText("SEARCHING")
        self.head.setText("Looking for your mouse pad…")
        lines = ["Checking everything connected to this computer. You do not need to unplug "
                 "or press anything.", "", "•  Wired (USB) devices", "•  Bluetooth devices"]
        if network:
            lines.append("•  Light controllers on your Wi-Fi network")
        self.body.setText("\n".join(lines))
        self.note.setText("If Windows asks whether to allow this program on your network, choose "
                          "Allow. It only looks for light controllers." if network else "")
        self._clear_rows()
        for b in (self.again, self.extra1, self.extra2):
            b.hide()

    def _on_network(self, scanning: bool) -> None:
        if not scanning:
            self._network_pending = False

    def _on_snapshot(self, snapshot) -> None:
        if self._stage != "searching":
            self._refresh_result()
            return
        if snapshot.started < self._asked or self._network_pending:
            return                         # that scan began before the question was asked
        waited = int((time.monotonic() - self._began) * 1000)
        self._reveal.start(max(0, self.MIN_SEARCH_MS - waited))

    # -- the answer ------------------------------------------------------------
    def _signature(self):
        found = self.core.found
        pad = self.core.mousepad
        return (found.verdict if found else None,
                tuple(d.key for d in (found.usable + found.possible + found.others)) if found else (),
                found.network_scanned if found else False, pad["match_id"] if pad else "",
                self.core.status.state, power_only_confirmed(self.core))

    def _refresh_result(self) -> None:
        if self._stage == "result" and self._signature() != self._shown:
            self._show_result()

    def _clear_rows(self) -> None:
        self.use_buttons = []
        while self.rows.count():
            item = self.rows.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _set_actions(self, first=None, second=None) -> None:
        """Each action is (button text, function) or None."""
        for button, action, attr in ((self.extra1, first, "_action1"), (self.extra2, second, "_action2")):
            setattr(self, attr, action[1] if action else None)
            button.setVisible(action is not None)
            if action:
                button.setText(action[0])

    def _run(self, action) -> None:
        if action is not None:
            action()

    def _go(self, page: str) -> None:
        self.accept()
        self.window_.show_page(page)

    def _double_check(self) -> None:
        ReplugDialog(self.core, self.window_).exec()
        self._show_result()

    def _copy_report(self) -> None:
        self.window_.copy_report()
        self.note.setText("Copied. Paste it into a message to whoever is helping you.")

    def _show_result(self) -> None:
        self._reveal.stop()
        self._give_up.stop()
        self._stage = "result"
        self._shown = self._signature()
        self._clear_rows()
        self.note.setText("")
        self.again.show()
        self.step.setText("RESULT")
        core = self.core
        found = core.found
        if found is None:
            self.head.setText("The search did not finish")
            self.body.setText("Windows did not hand over its device list in time. Press Search "
                              "again; if this keeps happening, restart the program.")
            self._set_actions()
            return
        if core.mousepad is not None:
            self._show_chosen()
        elif found.usable:
            self._show_choices(found)
        elif found.possible:
            self._show_possible(found)
        else:
            self._show_not_seen(found)
        problems = [n for n in (core.snapshot.notes if core.snapshot else []) if n]
        if problems and core.mousepad is None:
            self.note.setText((self.note.text() + "\n" if self.note.text() else "")
                              + "Part of the search could not run: " + "; ".join(problems) + ".")

    def _show_chosen(self) -> None:
        core = self.core
        pad, s = core.mousepad, core.status
        name = pad.get("name", "the lighting device")
        how = ("It was found automatically." if core.auto_chosen == pad["match_id"]
               else "This is the device you chose.")
        forget = ("Stop using it", core.forget_device)
        if s.state == "connected":
            self.head.setText(f"Found it: {name}")
            self.body.setText(
                f"{how} It is connected and its lights are being controlled now.\n\n"
                "Open Lighting Studio to pick colours. The first time, look at the pad and check "
                "that it really changes: Diagnostics → Run colour check does that with you.")
            self._set_actions(("Open Lighting Studio", lambda: self._go("studio")), forget)
        elif s.state == "needs-setup":
            self.head.setText(f"Found your controller board: {name}")
            self.body.setText(f"{how} It answered, but it has not been told yet what lights are "
                              "wired to it. Hardware Setup does that.")
            self._set_actions(("Open Hardware Setup", lambda: self._go("hardware")), forget)
        elif core.mousepad_device() is None:
            self.head.setText(f"{name} is not connected right now")
            self.body.setText("It was used before, but the computer cannot see it at the moment. "
                              "Plug it in and it reconnects by itself, with your lighting restored.")
            self._set_actions(forget)
        elif s.state == "error":
            self.head.setText(f"Found {name}, but could not connect to it")
            self.body.setText((s.error or "It did not answer.") + "\n\nThe program keeps trying "
                              "every few seconds.")
            self._set_actions(forget)
        else:
            self.head.setText(f"Found it: {name}")
            self.body.setText(f"{how} Connecting to its lighting…")
            self._set_actions(forget)

    def _show_choices(self, found: AutoFind) -> None:
        self.head.setText("Found lighting that can be controlled")
        self.body.setText(
            ("Choose the one that is your mouse pad." if len(found.usable) > 1 else
             "Is this your mouse pad? The search cannot be sure, so it asks before using it.")
            + " Nothing is sent to a device until you choose it.")
        for device in found.usable:
            card = QFrame()
            card.setObjectName("Card")
            line = QHBoxLayout(card)
            line.setContentsMargins(14, 10, 14, 10)
            text = QVBoxLayout()
            text.setSpacing(2)
            text.addWidget(label(device.name, "Good", wrap=False))
            text.addWidget(label(self._what(device), "Muted"))
            line.addLayout(text, 1)
            use = QPushButton("Use this one")
            use.clicked.connect(lambda _=False, d=device: self._use(d))
            self.use_buttons.append(use)
            line.addWidget(use)
            self.rows.addWidget(card)
        self._set_actions(None if found.network_scanned else ("Also search Wi-Fi", lambda: self.search(True)))

    @staticmethod
    def _what(device: DetectedDevice) -> str:
        if device.protocol == "wled" and device.network is not None:
            return (f"A Wi-Fi light controller with {plural(device.network.led_count, 'light')} "
                    f"at {device.network.host}.")
        if device.protocol == "mprgb-serial":
            return ("A controller board on USB. It is only used if it answers as this app's "
                    "add-on controller.")
        if device.protected:
            return (f"A {plain_kind(device)} with lights that can be controlled "
                    f"({device.bus_label}). Not chosen automatically because it is not only a light.")
        return f"A lighting device ({device.bus_label}) that offers the standard way to control lights."

    def _use(self, device: DetectedDevice) -> None:
        try:
            self.core.choose_device(device)
        except ValueError as exc:
            self.note.setText(str(exc))
            return
        self._show_result()

    def _show_possible(self, found: AutoFind) -> None:
        first = found.possible[0]
        self.head.setText("Found something that may be your mouse pad, but its lights "
                          "cannot be controlled")
        lines = []
        for device in found.possible:
            if unidentified(device):
                why = ("Windows can tell something is plugged in here, but the device never said "
                       "what it is. Another USB port or cable sometimes fixes that.")
            elif device.support == "unknown-protocol":
                why = ("It talks to the computer in its maker's private language. This program "
                       "does not guess commands, so it leaves the device alone until that exact "
                       "product has been confirmed.")
            else:
                why = "It talks to the computer, but offers no way to control lights."
            lines.append(f"•  {device_line(device)}\n    {why}")
        self.body.setText("\n\n".join(lines) + "\n\n" + (
            f"If {first.name} is not your mouse pad, your mouse pad was not found at all: use "
            "“Double-check by unplugging” to see which it is. To have the exact product looked "
            "into, use Copy diagnostic report and paste it to whoever is helping you."))
        self._set_actions(("Double-check by unplugging", self._double_check),
                          ("Copy diagnostic report", self._copy_report))

    def _show_not_seen(self, found: AutoFind) -> None:
        where = "USB and Bluetooth" + (", and your Wi-Fi network" if found.network_scanned else "")
        if found.others:
            seen = (f"{plural(len(found.others), 'device')} answered, and none of them is a mouse "
                    "pad or has lights a program can control:\n"
                    + "\n".join(f"•  {device_line(d)}" for d in found.others))
        else:
            seen = "Nothing connected that way answered at all."
        if power_only_confirmed(self.core):
            when = (self.core.settings.get("replug_result") or {}).get("when", "")
            self.head.setText("Your mouse pad only takes power from USB")
            self.body.setText(
                f"I searched {where} again just now. {seen}\n\n"
                f"The unplug test{' on ' + when if when else ''} confirmed it: nothing on the "
                "computer changes when the pad is unplugged. Its wire brings electricity to the "
                "lights but carries no messages, so no program can find it or change its colours. "
                "Hardware Setup shows the add-on controller that makes it controllable.")
            self._set_actions(("Open Hardware Setup", lambda: self._go("hardware")),
                              ("Run the unplug test again", self._double_check))
            return
        self.head.setText("I could not find your mouse pad")
        self.body.setText(
            f"I searched everything connected by {where}. {seen}\n\n"
            "What this usually means: the mouse pad's wire only brings power to the lights. A pad "
            "like that never tells the computer it is there, so no program can find it or change "
            "its colours.\n\n"
            "To be certain, use “Double-check by unplugging”. It takes about a minute and tells "
            "a power-only pad apart from one "
            + ("that is hiding among the devices above." if found.others else "the computer can see."))
        self._set_actions(("Double-check by unplugging", self._double_check),
                          ("Open Hardware Setup", lambda: self._go("hardware")) if found.network_scanned
                          else ("Also search Wi-Fi", lambda: self.search(True)))

    def done(self, result: int) -> None:
        self._reveal.stop()
        self._give_up.stop()
        super().done(result)


# ---------------------------------------------------------------------------
# Main window
# ---------------------------------------------------------------------------

class MainWindow(QMainWindow):
    NAV = [("dashboard", "Dashboard"), ("studio", "Lighting Studio"), ("devices", "Devices"),
           ("profiles", "Profiles"), ("hardware", "Hardware Setup"),
           ("diagnostics", "Diagnostics"), ("settings", "Settings")]

    def __init__(self, core: AppCore):
        super().__init__()
        self.core = core
        self._quitting = False
        self._finished = False
        self._tray_hint_shown = False
        self.show_search_on_start = False    # main.py turns this on for a normal start
        self._find_dialog: FindDialog | None = None
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.setMinimumSize(1000, 660)
        size = core.settings.get("window") or {}
        self.resize(int(size.get("w", 1180)), int(size.get("h", 760)))

        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        sidebar = QWidget()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(220)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 20, 14, 16)
        side.setSpacing(4)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(app_icon().pixmap(QSize(34, 34)))
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label("Mouse Pad RGB", "AppTitle", wrap=False))
        names.addWidget(label("Controller", "AppSubtitle", wrap=False))
        brand.addLayout(names, 1)
        side.addLayout(brand)
        side.addSpacing(18)

        self.stack = QStackedWidget()
        self.pages: dict[str, Page] = {
            "dashboard": DashboardPage(core, self), "studio": StudioPage(core, self),
            "devices": DevicesPage(core, self), "profiles": ProfilesPage(core, self),
            "hardware": HardwarePage(core, self), "diagnostics": DiagnosticsPage(core, self),
            "settings": SettingsPage(core, self)}
        self.nav_buttons: dict[str, QPushButton] = {}
        group = QButtonGroup(self)
        group.setExclusive(True)
        for key, text in self.NAV:
            b = QPushButton(text)
            b.setObjectName("Nav")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.show_page(k))
            group.addButton(b)
            side.addWidget(b)
            self.nav_buttons[key] = b
            self.stack.addWidget(self.pages[key])
        side.addStretch(1)
        self.side_status = label("", "Muted")
        side.addWidget(self.side_status)
        layout.addWidget(sidebar)
        layout.addWidget(self.stack, 1)
        self.statusBar().setSizeGripEnabled(True)
        self.status_text = QLabel("")
        self.status_text.setObjectName("Muted")
        self.statusBar().addWidget(self.status_text, 1)

        self._started = time.monotonic()
        self._preview_timer = QTimer(self)
        self._preview_timer.setInterval(33)
        self._preview_timer.timeout.connect(self._tick_preview)
        self._preview_timer.start()
        self._slow_timer = QTimer(self)
        self._slow_timer.setInterval(2000)
        self._slow_timer.timeout.connect(self._slow_refresh)
        self._slow_timer.start()

        core.snapshotChanged.connect(lambda _s: self.refresh())
        core.snapshotChanged.connect(self._first_search_done)
        core.engineChanged.connect(lambda _s: self.refresh())
        core.stateChanged.connect(lambda _s: self.refresh())
        core.mousepadChanged.connect(self.refresh)
        core.notification.connect(self.notify)
        core.updateChecked.connect(self._update_checked)
        core.updateInstalled.connect(self._update_installed)

        self.tray: QSystemTrayIcon | None = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(app_icon(), self)
            self.tray.setToolTip(APP_NAME)
            menu = QMenu()
            show = QAction("Open", self)
            show.triggered.connect(self.show_from_tray)
            quit_ = QAction("Quit", self)
            quit_.triggered.connect(self.quit)
            menu.addAction(show)
            menu.addSeparator()
            menu.addAction(quit_)
            self._tray_menu = menu
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()

        self.set_accent(str(core.settings.get("accent")), save=False)
        self.show_page("dashboard")

    # -- navigation ----------------------------------------------------------
    def show_page(self, key: str) -> None:
        self.stack.setCurrentWidget(self.pages[key])
        self.nav_buttons[key].setChecked(True)
        self.pages[key].refresh()

    def current_page(self) -> Page:
        return self.stack.currentWidget()        # type: ignore[return-value]

    def set_accent(self, accent: str, save: bool = True) -> None:
        if save:
            self.core.settings.set("accent", accent)
        QApplication.instance().setStyleSheet(theme.stylesheet(accent))
        self.pages["settings"].refresh()

    # -- refreshing ------------------------------------------------------------
    def refresh(self) -> None:
        self.current_page().refresh()
        level, head, _detail = summarize(self.core)
        self.side_status.setText(head)
        restyle(self.side_status, level if level in ("Good", "Warn", "Bad") else "Muted")
        s = self.core.status
        bits = [head]
        if s.connected:
            bits.append(f"{protocol_name(self.core, s.protocol)}, {s.zones} zone(s)")
        if self.core.snapshot is not None:
            bits.append(f"{len(self.core.snapshot.devices)} device(s) detected")
        self.status_text.setText("  " + "   ·   ".join(bits))

    def _slow_refresh(self) -> None:
        page = self.current_page()
        if isinstance(page, DiagnosticsPage):
            page.refresh()

    def _tick_preview(self) -> None:
        page = self.current_page()
        preview = getattr(page, "preview", None)
        if preview is None or not self.isVisible():
            return
        core = self.core
        connected = core.status.connected and core.zones > 0
        zones = core.zones if connected else PREVIEW_ZONES
        shown = core.override_state or core.state
        frame = effects.render(shown, time.monotonic() - self._started, zones)
        preview.set_frame(frame)
        preview.set_note("" if connected else PREVIEW_NOTE)

    # -- actions ---------------------------------------------------------------
    def find_mousepad(self) -> None:
        """Search for the mouse pad and show what was found."""
        if self._find_dialog is not None:
            self._find_dialog.raise_()
            self._find_dialog.activateWindow()
            return
        dialog = FindDialog(self.core, self)
        self._find_dialog = dialog
        dialog.finished.connect(self._find_closed)
        dialog.open()

    def _find_closed(self, _result: int = 0) -> None:
        if self._find_dialog is not None:
            self._find_dialog.deleteLater()
            self._find_dialog = None
        self.refresh()

    def _first_search_done(self, _snapshot=None) -> None:
        """The first time the program is used, show the search's answer without being asked."""
        if not self.show_search_on_start:
            return
        self.show_search_on_start = False
        if (self.isVisible() and not self.core.settings.get("first_search_shown")
                and self.core.mousepad is None):
            self.core.settings.set("first_search_shown", True)
            self.find_mousepad()

    # -- updates -----------------------------------------------------------------------
    def install_update(self) -> None:
        if self.core.install_update():
            self.pages["settings"].update_started()
            self.statusBar().showMessage("Downloading and installing the new version…")

    def _update_checked(self, info, _problem: str, asked: bool) -> None:
        """A check made at start-up found something: say so, and offer to install it."""
        if asked or info is None or not info.newer or self.core.update_blocker(info):
            return
        self.statusBar().showMessage(f"Version {info.version} is available: Settings → Update now.", 15000)
        if not self.isVisible() or QApplication.activeModalWidget() is not None:
            self.notify("New version available", f"Version {info.version} is ready: open Settings "
                        "and click Update now.")
            return
        answer = QMessageBox.question(
            self, "New version available",
            f"Version {info.version} of {APP_NAME} is available (this is {VERSION}).\n\n"
            "Update now? It takes a few seconds and the program restarts by itself.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes)
        if answer == QMessageBox.StandardButton.Yes:
            self.install_update()

    def _update_installed(self, ok: bool, message: str) -> None:
        if not ok:
            self.statusBar().showMessage(message, 15000)
            if self.isVisible():
                QMessageBox.warning(self, "Update", message)
            return
        root = updater.portable_root()
        log_ok = True
        try:
            updater.start_installed(root)
        except OSError as exc:
            log_ok = False
            QMessageBox.information(self, "Update", f"{message}\n\nIt could not be started "
                                    f"automatically ({exc}). Close this program and start it again.")
        if log_ok:
            self.quit()

    def run_replug_test(self) -> None:
        ReplugDialog(self.core, self).exec()
        self.refresh()

    def copy_report(self) -> None:
        QGuiApplication.clipboard().setText(self.core.report_text())
        self.statusBar().showMessage("Diagnostic report copied. Paste it wherever you need it.", 6000)

    def notify(self, title: str, text: str) -> None:
        self.statusBar().showMessage(f"{title}: {text}", 10000)
        if self.tray is not None and self.tray.supportsMessages():
            self.tray.showMessage(title, text, app_icon(), 6000)

    # -- window / tray ---------------------------------------------------------
    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_from_tray()

    def show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def quit(self) -> None:
        """Close the program completely (as opposed to hiding in the notification area)."""
        self._quitting = True
        self._finish()

    def _finish(self) -> None:
        if self._finished:
            return
        self._finished = True
        if not self.isMaximized() and self.isVisible():
            self.core.settings.set("window", {"w": self.width(), "h": self.height()})
        self._preview_timer.stop()
        self._slow_timer.stop()
        if self._find_dialog is not None:
            self._find_dialog.reject()
        if self.tray is not None:
            self.tray.hide()
        self.hide()
        self.core.shutdown()
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:
        to_tray = (not self._quitting and self.tray is not None
                   and bool(self.core.settings.get("minimize_to_tray")))
        if to_tray:
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(APP_NAME, "Still running here so your lighting keeps working. "
                                      "Right-click this icon and choose Quit to close it completely.",
                                      app_icon(), 6000)
            return
        event.accept()
        self._finish()
