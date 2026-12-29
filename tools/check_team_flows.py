"""End-user flow tests against real Qt controls with local synthetic messages, no account access."""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path[:0] = [".", "tests"]
from conftest import Fake
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QMenu,
    QPlainTextEdit,
    QPushButton,
)

from xinghuan.compose import GUEST, HOST, LOCAL, Picker
from xinghuan.service import Service
from xinghuan.team import STARTERS, extract_invite
from xinghuan.window import Main, theme

app = QApplication([])
assert app.platformName() == "offscreen"
for path in ("msyh.ttc", "msyhbd.ttc", "segoeui.ttf"):
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + path)
theme(app)
out = Path(".local/team-ui")
out.mkdir(exist_ok=True, parents=True)
stats = {}


def wait(predicate, seconds=12):
    limit = time.monotonic() + seconds
    while not predicate():
        if time.monotonic() > limit:
            raise TimeoutError("control did not enter expected state")
        QTest.qWait(32)


def snap(w, name):
    QTest.qWait(120)
    assert w.grab().save(str(out / (name + ".png")))


def click(w):
    assert w.isEnabled() and w.isVisible(), (w.objectName(), w.accessibleName())
    QTest.mouseClick(w, Qt.MouseButton.LeftButton)
    app.processEvents()


def choose(c, side):
    complete = []

    def drive():
        dlg = app.activeModalWidget()
        if not isinstance(dlg, Picker):
            return
        try:
            wait(lambda: dlg.list.count() > 0, 3)
            dlg.search.setText("视觉设计" if side == "A" else "可行性")
            wait(lambda: dlg.list.count() == 1 and dlg.ok.isEnabled(), 3)
            QTest.keyClick(dlg.search, Qt.Key.Key_Return)
            complete.append(True)
        finally:
            if dlg.isVisible():
                dlg.reject()

    QTimer.singleShot(75, drive)
    click(c.seats[side])
    assert complete and c.seats[side].choice


def window(path):
    w = Main(Service(path, Fake()), False)
    w.resize(1100, 750)
    w.show()
    wait(lambda: "CLI 就绪" in w.status.text())
    assert w.stack.currentWidget() == w.tea and w.newbtn.isChecked()
    w.create(HOST)
    assert w.newbtn.isChecked() and w.compose.mode == HOST and not w.compose.auto.isChecked()
    return w


def close(*windows):
    for w in windows:
        w.shutdown()
    for w in windows:
        w.service.worker.join(6)
        assert not w.service.worker.is_alive()
        w.hide()


def pick_more(c):
    def choose_action():
        menu = app.activePopupWidget()
        if isinstance(menu, QMenu):
            menu.setActiveAction(menu.actions()[0])
            QTest.keyClick(menu, Qt.Key.Key_Return)

    QTimer.singleShot(90, choose_action)
    click(c.more)
    assert c.topic.toPlainText() == STARTERS[3].topic


def edit_reply(view, text):
    def edit():
        dlg = app.activeModalWidget()
        if not isinstance(dlg, QDialog):
            return
        try:
            dlg.findChild(QPlainTextEdit).setPlainText(text)
            submit = next(b for b in dlg.findChildren(QPushButton) if b.text() == "应用修改")
            click(submit)
        finally:
            if dlg.isVisible():
                dlg.reject()

    QTimer.singleShot(70, edit)
    click(view.edit_button)
    assert view.draft.toPlainText() == text and view.r["phase"] == "review"


def entry(w, shared):
    c = w.compose
    dims = []
    for x, y in [(858, 610), (875, 635), (1000, 700), (1100, 750), (1130, 776)]:
        w.resize(x, y)
        QTest.qWait(145)
        delta = c.area.verticalScrollBar().maximum()
        assert delta == 0 and c.area.horizontalScrollBar().maximum() == 0
        assert c.consent.mapTo(w, QPoint()).y() + c.consent.height() <= w.height()
        dims.append([x, y, delta])
        if x in (858, 1100):
            snap(w, "home-" + str(x))
    stats["host_scroll"] = dims
    click(c.submit)
    assert "话题" in c.hint.text() and not w.states
    pick_more(c)
    click(c.presets[1])
    assert c.roles["B"].text() == STARTERS[1].second
    click(c.swap)
    assert c.roles["A"].text() == STARTERS[1].second and c.roles["B"].text() == STARTERS[1].first
    click(c.swap)
    assert c.roles["A"].text() == STARTERS[1].first
    click(c.consent)
    assert c.consent.isChecked()
    click(c.auto)
    assert not c.consent.isChecked()
    click(c.consent)
    c.roles["A"].setText("临时工作内容")
    assert not c.consent.isChecked()
    with patch("xinghuan.compose.confirm", return_value=False):
        click(c.presets[2])
        assert c.roles["A"].text() == "临时工作内容"
    click(w.localbtn)
    assert c.mode == LOCAL and c.auto.isChecked() and not c.topic.toPlainText()
    c.topic.setPlainText("本机专用草稿")
    w.create(HOST)
    assert c.roles["A"].text() == "临时工作内容" and "本机专用" not in c.topic.toPlainText()
    assert not c.consent.isChecked() and not c.auto.isChecked()
    c.method.setCurrentIndex(1)
    c.url.setText("https://relay.example.invalid/duet")
    c.creator.setText("A" * 43)
    c.url.setText("https://relay.example.invalid/another")
    assert not c.creator.text()
    c.method.setCurrentIndex(0)
    with patch.object(QFileDialog, "getExistingDirectory", return_value=str(shared)):
        click(c.browseBtn)
    click(c.pin)
    wait(lambda: c.pin.text() == "忘记位置")
    assert not w.service.client.sent
    print(
        "PASS default, five sizes, menu, required fields, consent reset, draft isolation, save location",
        flush=True,
    )


def exchange(a, b, shared):
    c, g = a.compose, b.compose
    assert c.folder.text() == str(shared) and not c.creator.text()
    click(c.presets[0])
    choose(c, "A")
    c.alias.setText("分析同事")
    c.rounds.setValue(1)
    c.gap.setValue(0)
    snap(a, "ready")
    assert "确认 1 次" in c.hint.text()
    click(c.submit)
    assert "授权" in c.hint.text() and not a.states
    click(c.consent)
    assert c.consent.isChecked()
    click(c.submit)
    wait(lambda: a.view.r and a.view.r["phase"] == "invited")
    snap(a, "invited")
    click(a.view.copy_only)
    wait(lambda: a.view.copy_only.text() == "已复制")
    token = app.clipboard().text()
    click(a.view.copy)
    wait(lambda: a.view.copy.text() == "已复制")
    note = app.clipboard().text()
    assert extract_invite(note) == token and str(shared) not in note and "分析同事" not in note
    b.create(GUEST)
    assert g.mode == GUEST
    g.token.setText(note + "\n" + token)
    click(g.submit)
    assert not g.spec and "多个" in g.hint.text()
    g.token.clear()
    g.token.setFocus()
    QTest.keyClick(g.token, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    assert extract_invite(g.token.text()) == token
    g.folder.setText(str(shared / "missing"))
    click(g.submit)
    wait(lambda: not g.busy)
    assert not g.spec and not b.states and "共享目录" in g.hint.text()
    g.folder.setText(str(shared))
    click(g.submit)
    wait(lambda: g.spec)
    choose(g, "B")
    click(g.auto)
    click(g.consent)
    click(g.replace_invite)
    assert not g.spec and g.token.isVisible() and not g.alias.text()
    g.token.setText(token)
    assert (
        not g.spec and not g.seats["B"].choice and not g.auto.isChecked() and not g.consent.isChecked()
    )
    click(g.submit)
    wait(lambda: g.spec)
    choose(g, "B")
    g.alias.setText("活动同事")
    click(g.consent)
    assert g.consent.isChecked()
    assert "确认 2 次" in g.hint.text()
    snap(b, "preview")
    click(g.submit)
    wait(lambda: b.view.r and b.view.r["phase"] == "joined" and a.view.r["phase"] == "confirm")
    assert not a.service.client.sent and not b.service.client.sent
    click(a.newbtn)
    assert a.pending.isVisible() and a.current is None
    click(a.pending)
    assert a.view.r["phase"] == "confirm"
    click(b.view.copy_pin)
    pin = app.clipboard().text()
    assert len(pin) == 6 and pin.isdigit()
    with patch("xinghuan.conversation.explain") as warning:
        a.view.code.setText("000000" if pin != "000000" else "999999")
        click(a.view.pair)
        wait(lambda: warning.called)
        assert a.view.r["phase"] == "confirm" and not a.service.client.sent
    a.view.code.setText(pin)
    app.clipboard().clear()
    click(a.view.pair)
    wait(lambda: a.view.r["phase"] == "review")
    text = (
        "活动参与率从 20% 提高到 25%，参与人数仍为 200 人。请判断是否有增量回访。\n"
        + "合成测试说明，检查长回复可读性。" * 24
    )
    edit_reply(a.view, text)
    snap(a, "review")
    click(a.view.approve)
    wait(lambda: b.view.r["phase"] == "incoming")
    assert not b.service.client.sent and not b.view.draft.isVisible()
    assert "活动参与率" in b.view.transcript.toPlainText()
    click(b.view.locate)
    QTest.qWait(60)
    assert b.view.transcript.verticalScrollBar().value() < 35
    snap(b, "incoming")
    click(b.view.pause)
    wait(lambda: b.view.r["paused"])
    assert not b.view.approve.isEnabled()
    click(b.view.pause)
    wait(lambda: not b.view.r["paused"])
    click(b.view.approve)
    wait(lambda: b.view.r["phase"] == "review")
    assert "参与人数仍为" in b.service.client.sent[0][1]
    last = "不能由参与率推断增量回访。需补齐次日回访人数和对照条件。"
    b.view.draft.setPlainText(last)
    click(b.view.approve)
    wait(lambda: all(w.view.r["phase"] == "done" for w in [a, b]))
    click(a.view.last)
    assert app.clipboard().text() == last
    app.clipboard().clear()
    target = shared.parent / "导出.txt"
    with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
        click(a.view.export_button)
    transcript = target.read_text(encoding="utf-8-sig")
    assert (
        text in transcript
        and last in transcript
        and token not in transcript
        and "分析同事" not in transcript
    )
    click(a.view.again)
    wait(lambda: a.current is None)
    assert (
        c.topic.toPlainText() == STARTERS[0].topic
        and not c.auto.isChecked()
        and not c.consent.isChecked()
    )
    assert c.seats["A"].choice and not c.alias.text()
    click(b.view.again)
    wait(lambda: b.current is None)
    assert g.mode == HOST and g.seats["A"].choice["id"] == b.service.client.tids[1]
    assert not g.seats["B"].choice and not g.consent.isChecked() and not g.auto.isChecked()
    assert [field.text() for field in g.roles.values()] == list(reversed(STARTERS[0].roles))
    assert len(b.service.client.sent) == 1 and len(a.service.client.sent) == 1
    click(c.pin)
    wait(lambda: not c.saved)
    stats["decisions"] = ["host outgoing", "guest incoming", "guest outgoing"]
    print(
        "PASS live widgets, both pickers, paste, invalidation, wrong code, review, pause, export, repeat, forget",
        flush=True,
    )


def check():
    with tempfile.TemporaryDirectory(prefix="duet-ux-") as home:
        root = Path(home)
        shared = root / "共享区"
        shared.mkdir()
        a = window(root / "host")
        try:
            entry(a, shared)
        finally:
            close(a)
        a, b = window(root / "host"), window(root / "guest")
        try:
            exchange(a, b, shared)
        finally:
            close(a, b)
        a = window(root / "host")
        try:
            assert a.states and a.current is None and a.compose.mode == HOST
            assert not a.compose.folder.text()
            assert not a.service.client.sent
            print("PASS reopen with history, no side effects", flush=True)
        finally:
            close(a)
    (out / "report.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    check()
