import os
import sys
from pathlib import Path

sys.path.insert(0, ".")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from importlib.metadata import distribution

from PIL import Image
from PySide6.QtWidgets import QApplication

from xinghuan.visual import mark

app = QApplication([])
root = Path("docs/licenses")
root.mkdir(exist_ok=True, parents=True)
png = Path("docs/star.png")
mark(256, True).save(str(png))
im = Image.open(png)
im.save("docs/star.ico", sizes=[(n, n) for n in [16, 24, 32, 40, 48, 64, 128, 256]])
(root / "Python.txt").write_bytes((Path(sys.base_prefix) / "LICENSE.txt").read_bytes())
for name in ["PyNaCl", "cffi", "waitress", "PyInstaller", "pycparser"]:
    pkg = distribution(name)
    for f in pkg.files:
        if not f.name.lower().startswith(("license", "copying")):
            continue
        (root / (name + "-" + f.name + ("" if f.name.endswith(".txt") else ".txt"))).write_bytes(
            pkg.locate_file(f).read_bytes()
        )
for name in ["LGPL-3.0", "GPL-3.0"]:
    assert "Version 3, 29 June 2007" in (root / (name + ".txt")).read_text(encoding="utf8")
