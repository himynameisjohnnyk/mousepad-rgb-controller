"""Dark theme with a customisable accent colour."""
from __future__ import annotations

from PySide6.QtGui import QColor

BG = "#0B0D12"
SURFACE = "#12151D"
CARD = "#171B25"
RAISED = "#1F2430"
BORDER = "#2A3040"
TEXT = "#E8EBF2"
MUTED = "#8D95A8"
GOOD = "#3DDC84"
WARN = "#FFB02E"
BAD = "#FF5C6C"

ACCENT_PRESETS = ["#00B4FF", "#7C4DFF", "#FF2E88", "#00E5A0", "#FF8A00", "#FF3B3B"]


def readable_on(color: str) -> str:
    c = QColor(color)
    luminance = 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue()
    return "#0B0D12" if luminance > 150 else "#FFFFFF"


def stylesheet(accent: str) -> str:
    a = QColor(accent)
    if not a.isValid():
        accent, a = ACCENT_PRESETS[0], QColor(ACCENT_PRESETS[0])
    on_accent = readable_on(accent)
    hover = a.lighter(118).name()
    pressed = a.darker(118).name()
    soft = f"rgba({a.red()}, {a.green()}, {a.blue()}, 0.16)"
    return f"""
* {{ font-family: "Segoe UI Variable", "Segoe UI", "Inter", "Noto Sans", sans-serif; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QDialog {{ background: {BG}; }}
QWidget#Sidebar {{ background: {SURFACE}; border-right: 1px solid {BORDER}; }}
QWidget#Page {{ background: {BG}; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}

QLabel#AppTitle {{ font-size: 13pt; font-weight: 700; }}
QLabel#AppSubtitle {{ color: {MUTED}; font-size: 8.5pt; }}
QLabel#PageTitle {{ font-size: 18pt; font-weight: 700; }}
QLabel#PageHint {{ color: {MUTED}; }}
QLabel#CardTitle {{ color: {MUTED}; font-size: 8.5pt; font-weight: 700; letter-spacing: 1px; }}
QLabel#Big {{ font-size: 15pt; font-weight: 700; }}
QLabel#Muted {{ color: {MUTED}; }}
QLabel#Good {{ color: {GOOD}; font-weight: 600; }}
QLabel#Warn {{ color: {WARN}; font-weight: 600; }}
QLabel#Bad {{ color: {BAD}; font-weight: 600; }}
QLabel#Banner {{ background: rgba(255, 176, 46, 0.12); border: 1px solid rgba(255, 176, 46, 0.45);
    border-radius: 8px; padding: 9px 12px; color: {WARN}; }}
QLabel#BannerGood {{ background: rgba(61, 220, 132, 0.10); border: 1px solid rgba(61, 220, 132, 0.40);
    border-radius: 8px; padding: 9px 12px; color: {GOOD}; }}
QLabel#Step {{ background: {RAISED}; border-radius: 8px; padding: 12px 14px; }}

QFrame#Card {{ background: {CARD}; border: 1px solid {BORDER}; border-radius: 12px; }}

QPushButton {{ background: {RAISED}; border: 1px solid {BORDER}; border-radius: 8px; padding: 7px 14px; }}
QPushButton:hover {{ border-color: {accent}; }}
QPushButton:pressed {{ background: {BORDER}; }}
QPushButton:disabled {{ color: #5B6274; border-color: #1E2330; background: #151923; }}
QPushButton#Primary {{ background: {accent}; color: {on_accent}; border: 1px solid {accent}; font-weight: 700; }}
QPushButton#Primary:hover {{ background: {hover}; border-color: {hover}; }}
QPushButton#Primary:pressed {{ background: {pressed}; }}
QPushButton#Primary:disabled {{ background: #2A3040; color: #6B7286; border-color: #2A3040; }}
QPushButton#Nav {{ background: transparent; border: none; border-radius: 8px; padding: 10px 14px;
    text-align: left; color: {MUTED}; font-weight: 600; }}
QPushButton#Nav:hover {{ background: {RAISED}; color: {TEXT}; }}
QPushButton#Nav:checked {{ background: {soft}; color: {TEXT}; border-left: 3px solid {accent}; }}
QPushButton#Effect {{ padding: 10px 8px; text-align: center; }}
QPushButton#Effect:checked {{ background: {soft}; border: 1px solid {accent}; font-weight: 700; }}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QPlainTextEdit {{ background: {SURFACE}; border: 1px solid {BORDER};
    border-radius: 7px; padding: 6px 8px; selection-background-color: {accent}; selection-color: {on_accent}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border-color: {accent}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {CARD}; border: 1px solid {BORDER}; selection-background-color: {soft}; }}
QPlainTextEdit {{ font-family: "Cascadia Mono", "Consolas", "DejaVu Sans Mono", monospace; font-size: 9pt; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{ width: 16px; border: none; }}

QSlider::groove:horizontal {{ height: 6px; background: {RAISED}; border-radius: 3px; }}
QSlider::sub-page:horizontal {{ background: {accent}; border-radius: 3px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px;
    background: {TEXT}; border: 2px solid {accent}; }}
QSlider::groove:horizontal:disabled, QSlider::sub-page:horizontal:disabled {{ background: #1A1E28; }}

QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {BORDER}; background: {SURFACE}; }}
QCheckBox::indicator:checked {{ background: {accent}; border-color: {accent}; }}

QTreeWidget, QListWidget {{ background: {SURFACE}; border: 1px solid {BORDER}; border-radius: 10px;
    outline: none; alternate-background-color: #151923; }}
QTreeWidget::item, QListWidget::item {{ padding: 7px 6px; border: none; }}
QTreeWidget::item:selected, QListWidget::item:selected {{ background: {soft}; color: {TEXT}; }}
QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; border-bottom: 1px solid {BORDER};
    padding: 7px 6px; font-weight: 700; font-size: 8.5pt; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {BORDER}; border-radius: 4px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: #3A4258; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {BORDER}; border-radius: 4px; min-width: 28px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; border: none; height: 0; width: 0; }}

QToolTip {{ background: {RAISED}; color: {TEXT}; border: 1px solid {BORDER}; padding: 5px 8px; }}
QMenu {{ background: {CARD}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 5px; }}
QMenu::item:selected {{ background: {soft}; }}
QStatusBar {{ background: {SURFACE}; border-top: 1px solid {BORDER}; color: {MUTED}; }}
QMessageBox QLabel {{ font-size: 10pt; }}
"""
