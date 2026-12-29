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
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from test_group_client import Rooms

from xinghuan.common import Offline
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
        page.unbind.click()
        wait(lambda: page.refresh.isVisible() and page.refresh.isEnabled())
        assert api.calls[-1]["op"] == "room_unbind" and win.tea.connected
        print("PASS tea entry, background RPC, picker, bind, decline, confirm, edit, unbind")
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
