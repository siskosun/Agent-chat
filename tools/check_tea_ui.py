"""Offscreen product flows with real local employee HTTP sessions. No operating-system input."""

import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from check_tea import API, HOME, Browser, Fake, sandbox
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from xinghuan.compose import Picker
from xinghuan.service import Service
from xinghuan.tea_page import INBOX, TEA, People
from xinghuan.team import STARTERS
from xinghuan.window import Main, theme

app = QApplication([])
assert app.platformName() == "offscreen"
for f in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
theme(app)
app.setQuitOnLastWindowClosed(False)
out = HOME / ".local" / "tea-ui"
out.mkdir(exist_ok=True, parents=True)


def wait(predicate, seconds=40):
    until = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > until:
            raise TimeoutError("UI timeout")
        app.processEvents()
        time.sleep(0.035)


def click(w):
    assert w.isVisible() and w.isEnabled(), (w.objectName(), w.isVisible(), w.isEnabled())
    QTest.mouseClick(w, Qt.LeftButton)
    app.processEvents()


def agree(c):
    QTest.mouseClick(c.consent, Qt.LeftButton, Qt.NoModifier, QPoint(9, c.consent.height() // 2))
    assert c.consent.isChecked()


def snap(w, tag):
    QTest.qWait(150)
    assert w.grab().save(str(out / (tag + ".png")))


def select(trigger, cls, matches):
    result = []

    def drive():
        dlg = app.activeModalWidget()
        try:
            assert isinstance(dlg, cls)
            wait(lambda: dlg.list.count() > 0)
            items = [i for i in range(dlg.list.count()) if matches(dlg.list.item(i).data(Qt.UserRole))]
            assert len(items) == 1, items
            dlg.list.setCurrentRow(items[0])
            if cls is People:
                snap(dlg, "people")
            click(dlg.ok)
            result.append(True)
        except Exception as exc:  # noqa: BLE001 - forward failures out of the Qt callback
            result.append(exc)
            if isinstance(dlg, QDialog):
                dlg.reject()

    QTimer.singleShot(95, drive)
    click(trigger)
    assert result == [True], result


def drive(url, path, clients, topic=None, rounds=3, live=False):
    windows = []
    try:
        for i, uid in enumerate(("ops", "qa")):
            base = path / uid
            svc = Service(base, clients[i], API(url))
            window = Main(svc, tray=False)
            windows.append(window)
            window.resize(1080, 764)
            window.show()
            wait(lambda window=window: "CLI 就绪" in window.status.text())
            c = window.tea
            assert window.stack.currentWidget() == c and window.newbtn.isChecked()
            if i == 0:
                snap(window, "welcome")
            handler = Browser(url, uid)
            opened = []
            with patch(
                "xinghuan.tea_page.QDesktopServices.openUrl",
                side_effect=lambda u, opened=opened: opened.append(u.toString()) or True,
            ):
                click(c.connectbtn)
                wait(lambda opened=opened: opened)
            assert opened[0].startswith(url + "/duet/link?id=")
            pending = opened[0].split("=")[1]
            assert c.device == pending[:8].upper()
            handler.request("/duet/approve", {"id": pending})
            click(c.retry)
            wait(lambda c=c: c.connected)
            assert c.outbound.isVisible()
        a, b = windows
        x, y = a.tea, b.tea
        select(x.to, People, lambda p: p["id"] == "qa")
        select(x.seats[TEA], Picker, lambda p: p["id"] == clients[0].tids[0])
        x.apply(STARTERS[0])
        if topic:
            x.topic.setPlainText(topic)
            x.roles[0].setText("发送端 · 复述自己原会话中的时间、代号，收到样本数后合并条件")
            x.roles[1].setText("接收端 · 复述自己原会话中的数量、代号，并准确汇总两端条件")
        x.rounds.setValue(rounds)
        x.gap.setValue(1)
        assert not x.send.isEnabled()
        agree(x)
        x.gap.setValue(0)
        assert not x.consent.isChecked()
        agree(x)
        if not live:
            snap(a, "invite")
        click(x.send)
        wait(lambda: bool(a.current))
        rid = a.current
        wait(lambda: bool(b.invitations), 32)
        assert not clients[0].sent and not clients[1].sent
        assert a.states[rid]["phase"] == "invited" and not a.view.share.isVisible()
        click(b.joinbtn)
        assert not y.send.isEnabled() and not y.consent.isChecked()
        select(y.seats[INBOX], Picker, lambda p: p["id"] == clients[1].tids[-1])
        assert not y.send.isEnabled()
        agree(y)
        if not live:
            snap(b, "accept")
        started = time.monotonic()
        click(y.send)
        wait(lambda: bool(b.current))
        assert b.current == rid
        last = (-1, -1)
        while time.monotonic() - started < (480 if live else 125):
            app.processEvents()
            time.sleep(0.075)
            both = [w.states[rid] for w in windows]
            if any(r["paused"] or r["phase"] in ("stopped", "expired") for r in both):
                raise AssertionError([(r["phase"], r["reason"]) for r in both])
            steps = tuple(len(c.sent) for c in clients)
            if steps != last:
                print("submissions", steps, flush=True)
                last = steps
            if all(r["phase"] == "done" for r in both):
                break
        else:
            raise TimeoutError([(w.states[rid]["phase"], w.states[rid]["note"]) for w in windows])
        elapsed = round(time.monotonic() - started, 3)
        records = [[m["body"] for m in obj["history"]] for obj in both]
        assert records[0] == records[1] and len(records[0]) == rounds * 2 and last == (rounds, rounds)
        if not live:
            snap(a, "complete")
            a.resize(880, 620)
            click(a.newbtn)
            snap(a, "narrow")
            click(a.localbtn)
            assert a.stack.currentWidget() == a.compose
            snap(a, "legacy")
        return {
            "from_confirmation_sec": elapsed,
            "paired": True,
            "no_turns_before_consent": True,
            "completed": last,
            "messages": records[0],
        }
    finally:
        for w in windows:
            w.shutdown()
        for w in windows:
            w.service.worker.join(12)
            assert not w.service.worker.is_alive()
            w.hide()
        app.processEvents()


if __name__ == "__main__":
    with sandbox() as url, tempfile.TemporaryDirectory() as path:
        result = drive(url, Path(path), [Fake(), Fake()])
        print(result)
    (out / "ui.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
