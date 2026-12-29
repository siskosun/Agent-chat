"""Two offscreen desktop windows with independent stores. This harness never invokes Codex."""

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path[:0] = [".", "tests"]
from conftest import Fake
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from xinghuan.service import Service
from xinghuan.window import Main, theme

app = QApplication([])
for f in ["msyh.ttc", "msyhbd.ttc", "segoeui.ttf"]:
    QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + f)
theme(app)


def wait(test, timeout=15):
    start = time.monotonic()
    while not test():
        app.processEvents()
        if time.monotonic() - start > timeout:
            raise TimeoutError("UI condition")
        time.sleep(0.035)


def verify(tmp):
    a = Main(Service(tmp / "left", Fake()), False)
    b = Main(Service(tmp / "right", Fake()), False)
    try:
        a.show()
        b.show()
        wait(lambda: all("CLI 就绪" in win.status.text() for win in (a, b)))
        shared = tmp / "同事共享目录"
        shared.mkdir()
        assert a.stack.currentWidget() == a.tea
        a.create(1)
        c = a.compose
        assert c.mode == 1 and a.newbtn.isChecked()
        c.folder.setText(str(shared))
        c.topic.setPlainText("茶室开幕邀请")
        c.seats["A"].choose(a.service.client.threads()["rows"][0])
        c.rounds.setValue(1)
        c.gap.setValue(0)
        c.submit.click()
        assert not c.busy and not a.states and not c.auto.isChecked()
        c.consent.setChecked(True)
        c.submit.click()
        wait(lambda: a.view.r and a.view.r["phase"] == "invited")
        codes = []
        a.service.ask("invite", lambda out, err: codes.append(out), rid=a.current)
        wait(lambda: codes)
        b.create(2)
        g = b.compose
        g.token.setText(codes[0])
        g.folder.setText(str(shared))
        g.submit.click()
        wait(lambda: g.spec)
        assert "茶室开幕邀请" in g.previewText.toPlainText() and not g.auto.isChecked()
        g.seats["B"].choose(b.service.client.threads()["rows"][1])
        g.consent.setChecked(True)
        g.submit.click()
        wait(lambda: b.view.r and b.view.r["phase"] == "joined" and a.view.r["phase"] == "confirm")
        assert not a.service.client.sent and not b.service.client.sent
        a.view.code.setText(b.view.mycode.text())
        a.view.pair.click()
        wait(lambda: a.view.r["phase"] == "review")
        a.view.draft.setPlainText("第一条手动修订的内容")
        first = a.view.r
        # Simulate switching discussions while the operator edits a pending reply.
        other = dict(first, id="0" * 32, review="独立讨论原文")
        a.view.render(other)
        assert a.view.draft.toPlainText() == "独立讨论原文"
        a.view.draft.clear()
        a.view.render(first)
        assert a.view.draft.toPlainText() == "第一条手动修订的内容"
        a.view.render(other)
        assert not a.view.draft.toPlainText()
        a.view.render(first)
        assert not a.service.client.sent[1:]
        assert a.view.draft.toPlainText() == "第一条手动修订的内容"
        a.view.approve.click()
        wait(lambda: b.view.r["phase"] == "incoming")
        assert b.view.draft.isReadOnly() and not b.service.client.sent
        assert not a.view.edits and not b.view.edits
        assert b.view.draft.toPlainText() == "第一条手动修订的内容"
        b.view.pause.click()
        wait(lambda: b.view.r["paused"])
        assert not b.view.approve.isEnabled()
        b.view.pause.click()
        wait(lambda: not b.view.r["paused"])
        b.view.approve.click()
        wait(lambda: b.view.r["phase"] == "review")
        assert not b.view.draft.isReadOnly()
        b.view.approve.click()
        wait(lambda: all(w.view.r["phase"] == "done" for w in (a, b)))
        assert all(len(w.service.client.sent) == 1 and len(w.view.r["history"]) == 2 for w in (a, b))
        print("PASS pair, consent, preview, isolated drafts, review incoming, pause/resume, receipt")
    finally:
        a.shutdown()
        b.shutdown()
        a.service.worker.join(8)
        b.service.worker.join(8)
        assert not a.service.worker.is_alive() and not b.service.worker.is_alive()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        verify(Path(home))
