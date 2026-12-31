"""Exercise the real service and dialog with offline HTTP and Codex doubles."""

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path[:0] = [".", "tests"]
from conftest import Fake
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from test_group_client import Rooms

from xinghuan.common import Offline, Problem
from xinghuan.service import Service
from xinghuan.vault import Vault
from xinghuan.window import Main, theme

app = QApplication([])
theme(app)


def wait(test):
    end = time.monotonic() + 15
    while not test():
        app.processEvents()
        if time.monotonic() > end:
            raise TimeoutError("group dialog")
        time.sleep(0.03)


class SlowRooms(Rooms):
    gate = threading.Event()
    started = threading.Event()

    def post(self, path, secret, body):
        if body["op"] == "room_list":
            self.started.set()
            self.gate.wait(10)
        return super().post(path, secret, body)


def verify(home):
    api = SlowRooms()
    vault = Vault(home)
    vault.device(api.config)
    vault.close()
    service = Service(home, Fake(), api)
    win = Main(service, False)
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        assert win.stack.currentWidget() == win.tea
        win.tea.groupbtn.click()
        page = win.tea.group
        page.refresh.click()
        wait(api.started.is_set)
        replies = []
        service.ask("diagnose", lambda result, error: replies.append(result))
        wait(lambda: replies)
        assert replies[0] and not page.rooms.count()
        api.gate.set()
        wait(lambda: page.rooms.count())

        def select():
            dlg = app.activeModalWidget()
            if not dlg or not dlg.list.count():
                QTimer.singleShot(50, select)
                return
            dlg.list.setCurrentRow(0)
            dlg.ok.click()

        QTimer.singleShot(50, select)
        page.pick.click()
        page.consent.setChecked(True)
        page.bind.click()
        wait(lambda: page.accept.isEnabled())
        assert not service.client.sent

        def dialog_click(label):
            done = []

            def drive():
                dlg = app.activeModalWidget()
                if not isinstance(dlg, QMessageBox):
                    QTimer.singleShot(30, drive)
                    return
                try:
                    next(b for b in dlg.buttons() if b.text() == label).click()
                    done.append(True)
                except Exception as exc:  # noqa: BLE001 - forward failures out of the Qt callback
                    done.append(exc)
                    dlg.reject()

            QTimer.singleShot(50, drive)
            return done

        assert page.modebar.isVisible() and page.modebtn.isEnabled()
        assert page.modebtn.text() == "切换为自动讨论"
        assert "当前模式：逐条确认" in page.modeinfo.text()
        assert api.room["label"] in page.modeinfo.text() and "· A" in page.modeinfo.text()
        page.resize(480, 610)
        app.processEvents()
        for widget in (page.modeinfo, page.modebtn):
            assert widget.isVisible(), widget.objectName()
            corner = widget.mapTo(page, QPoint(0, 0))
            assert corner.x() >= 0 and corner.y() >= 0
            assert corner.x() + widget.width() <= page.width()
            assert corner.y() + widget.height() <= page.height()
        page.resize(565, 610)
        app.processEvents()

        outcome = dialog_click("取消")
        page.modebtn.click()
        wait(lambda: outcome)
        assert outcome == [True]
        assert service.last_group.get("mode") == "review" and not service.last_group.get("switching")
        assert not [c for c in api.calls if c["op"] == "room_bind" and c["mode"] == "auto"]

        outcome = dialog_click("确认切换为自动讨论")
        page.modebtn.click()
        wait(
            lambda: service.last_group.get("mode") == "auto"
            and not service.last_group.get("switching")
            and page.modebtn.text() == "切回逐条确认"
            and not page.state.get("switching")
            and not page.state.get("busy")
        )
        assert outcome == [True]
        assert "当前模式：自动讨论" in page.modeinfo.text()
        assert [c for c in api.calls if c["op"] == "room_bind"][-1]["mode"] == "auto"
        polls = sum(c["op"] == "room_poll" for c in api.calls)
        wait(lambda: sum(c["op"] == "room_poll" for c in api.calls) > polls)
        assert not service.client.sent and page.accept.isEnabled()
        assert service.last_group.get("phase") == "confirm"

        page.modebtn.click()
        wait(
            lambda: service.last_group.get("mode") == "review"
            and not service.last_group.get("switching")
            and page.modebtn.text() == "切换为自动讨论"
            and not page.state.get("switching")
            and not page.state.get("busy")
        )
        assert "当前模式：逐条确认" in page.modeinfo.text()
        assert [c for c in api.calls if c["op"] == "room_bind"][-1]["mode"] == "review"
        page.cancel.click()
        wait(lambda: api.results)
        assert api.results[0]["status"] == "declined" and not service.client.sent
        api.job = {
            "roomId": "room",
            "slot": "A",
            "revision": 1,
            "jobId": "next",
            "events": [{"actor": "B", "seq": 2, "text": "取名"}],
        }
        wait(lambda: page.jid == "next" and page.accept.isEnabled())
        page.accept.click()
        wait(lambda: page.editor.isVisible())
        page.editor.setPlainText("星海")
        page.accept.click()
        wait(lambda: len(api.results) == 2)
        assert api.results[-1]["text"] == "星海" and len(service.client.sent) == 1
        wait(
            lambda: page.modebtn.isEnabled()
            and not page.state.get("phase")
            and not page.state.get("busy")
        )

        before = len([c for c in api.calls if c["op"] == "room_bind"])
        api.bind_error = Problem("拒绝")
        outcome = dialog_click("确认切换为自动讨论")
        page.modebtn.click()
        wait(lambda: "服务器未接受模式切换" in page.status.text())
        assert outcome == [True]
        assert service.last_group.get("mode") == "review"
        assert not service.last_group.get("switching")
        assert page.modebtn.text() == "切换为自动讨论"
        assert "逐条确认" in page.status.text() and "服务器未接受模式切换" in page.status.text()
        assert service.last_group.get("label") == api.room["label"]
        assert len([c for c in api.calls if c["op"] == "room_bind"]) == before + 1
        api.bind_error = None

        page.unbind.click()
        wait(lambda: page.refresh.isVisible() and page.refresh.isEnabled())
        assert api.calls[-1]["op"] == "room_unbind" and win.tea.connected
        print("PASS tea entry, background RPC, picker, bind, decline, confirm, edit, unbind")
        print("PASS mode row, confirm dialog, auto fence, manual switch, sync failure, narrow width")
    finally:
        api.gate.set()
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


def verify_offline(home):
    api = Rooms()
    api.error = Offline("down")
    client = Fake()
    vault = Vault(home)
    vault.device(api.config)
    with vault.group_write():
        vault.group_state(
            "desktop",
            "binding",
            dict(
                api.room,
                tid=client.tids[0],
                identity=[api.site, "owner", "device"],
                job=api.job,
                phase="preview",
                draft="private",
            ),
        )
    vault.close()
    service = Service(home, client, api)
    win = Main(service, False)
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible() and api.calls)
        assert not win.tea.connected
        win.tea.groupbtn.click()
        page = win.tea.group
        assert page.unbind.isEnabled() and not page.accept.isEnabled() and not page.editor.toPlainText()
        assert page.modebar.isVisible() and not page.modebtn.isEnabled()
        assert "当前模式：逐条确认" in page.modeinfo.text()
        page.unbind.click()
        wait(lambda: service.last_group.get("stopping"))
        assert not api.results and not client.sent
        print("PASS offline local stop before authorization")
    finally:
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
        verify_offline(Path(tmp) / "offline")
