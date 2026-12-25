"""Draws the app icon and writes assets/app.ico (used for the .exe file itself)."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PIL import Image                              # noqa: E402
from PySide6.QtCore import QSize                   # noqa: E402
from PySide6.QtWidgets import QApplication         # noqa: E402

app = QApplication.instance() or QApplication([])
from interface import app_icon                     # noqa: E402

out = ROOT / "assets"
out.mkdir(exist_ok=True)
png = out / "app-256.png"
app_icon().pixmap(QSize(256, 256)).save(str(png))
Image.open(png).save(out / "app.ico", sizes=[(s, s) for s in (16, 24, 32, 48, 64, 128, 256)])
print("wrote", out / "app.ico")
