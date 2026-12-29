"""Render the actual Qt windows with synthetic metadata. No Codex invocation."""

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path[:0] = [".", "tests"]
from conftest import Fake
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from xinghuan.compose import Picker
from xinghuan.service import Service
from xinghuan.window import Main, theme

app = QApplication([])
Path(".local").mkdir(exist_ok=True)

for f in ["msyh.ttc", "msyhbd.ttc", "segoeui.ttf"]:
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
theme(app)
temp = tempfile.TemporaryDirectory()
c = Fake()
s = Service(Path(temp.name), c)
w = Main(s, tray=False)
w.resize(1100, 750)
w.show()


def snap(name, view=w):
    QTest.qWait(120)
    view.grab().save(f".local/{name}.png")


def wait(test, timeout=8):
    t = time.monotonic()
    while not test():
        app.processEvents()
        if time.monotonic() - t > timeout:
            raise RuntimeError("timeout")
        QTest.qWait(60)


wait(lambda: "CLI 就绪" in w.status.text())
snap("home")
d = Picker(w, s, "A")
d.show()
wait(lambda: d.list.count() == 2)
snap("picker", d)
d.reject()
w.create(1)
snap("invite")
w.create(2)
snap("join")
w.create(0)
for i, side in enumerate("AB"):
    w.compose.seats[side].choose(c.threads()["rows"][i])
w.compose.topic.setPlainText("设计一张雨天茶室的纸质邀请卡")
w.compose.rounds.setValue(2)
w.compose.gap.setValue(0)
w.compose.auto.setChecked(False)
snap("form")
w.compose.submit.click()
wait(lambda: w.view.r and w.view.r["phase"] == "review")
snap("review")
for n in range(4):
    wait(lambda expected=n: w.view.r["phase"] == "review" and len(w.view.r["history"]) == expected)
    w.view.approve.click()
wait(lambda: w.view.r["phase"] == "done")
snap("finished")
w.resize(875, 635)
snap("small")
w.create(0)
snap("smallhome")
w.shutdown()
s.worker.join(5)
temp.cleanup()
print("rendered")
