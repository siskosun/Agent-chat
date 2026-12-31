"""Exercise the real service and dialog with offline HTTP and Codex doubles."""

import os
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path[:0] = [".", "tests"]
from conftest import Fake
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox
from test_group_client import AgentsAPI, Rooms, V2_ID, make_job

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


def click_message(label, seen=None, expect=None):
    """Click a button on the next modal QMessageBox; optionally record its text."""
    done = []

    def drive():
        dlg = app.activeModalWidget()
        if not isinstance(dlg, QMessageBox):
            QTimer.singleShot(30, drive)
            return
        try:
            if seen is not None:
                seen.append(dlg.text())
            buttons = [b.text() for b in dlg.buttons()]
            if expect is not None:
                assert expect in buttons, buttons
            next(b for b in dlg.buttons() if b.text() == label).click()
            done.append(True)
        except Exception as exc:  # noqa: BLE001 - forward failures out of the Qt callback
            done.append(exc)
            dlg.reject()

    QTimer.singleShot(50, drive)
    return done


def choose_thread(tid, seen=None):
    """Drive the real Picker dialog (QDialog.exec) and pick the row with tid."""
    done = []

    def drive():
        dlg = app.activeModalWidget()
        if not dlg or not hasattr(dlg, "list") or not dlg.list.count():
            QTimer.singleShot(40, drive)
            return
        try:
            rows = [
                dlg.list.item(i).data(Qt.ItemDataRole.UserRole) for i in range(dlg.list.count())
            ]
            if seen is not None:
                seen.append(([r["id"] for r in rows], dlg.excluded, dlg.state.text()))
            idx = next((i for i, r in enumerate(rows) if r["id"] == tid), None)
            if idx is None:
                dlg.reject()
            else:
                dlg.list.setCurrentRow(idx)
                dlg.ok.click()
            done.append(True)
        except Exception as exc:  # noqa: BLE001
            done.append(exc)
            dlg.reject()

    QTimer.singleShot(50, drive)
    return done


def assert_inside(page, widgets):
    for widget in widgets:
        assert widget.isVisible(), widget
        corner = widget.mapTo(page, QPoint(0, 0))
        assert corner.x() >= 0 and corner.y() >= 0, widget
        assert corner.x() + widget.width() <= page.width(), (
            widget,
            corner,
            widget.width(),
            page.width(),
        )
        assert corner.y() + widget.height() <= page.height(), (
            widget,
            corner,
            widget.height(),
            page.height(),
        )


def verify_v2(home):
    """agentsV2: A and C on one employee/device, B on another; selection, unbind, narrow width."""
    api = AgentsAPI()
    api.add_device("qa", "device-b", "s-b")
    for name, secret in (("owner", "test"), ("b", "s-b")):
        vault = Vault(home / name)
        vault.device(api.config(secret))
        vault.close()
    client = Fake()
    tids = list(client.tids)
    fb = Fake()
    service = Service(home / "owner", client, api)
    other = Service(home / "b", fb, api)
    win = Main(service, False)
    win_b = Main(other, False)
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        win.tea.groupbtn.click()
        page = win.tea.group
        page.refresh.click()
        wait(
            lambda: (service.last_group or {}).get("protocol") == "v2"
            and page.v2rooms.count() == 1
            and page.agents.isVisible()
            and not page.state.get("busy")
        )
        # V2 layout replaces the V1 form; the V1 controls are untouched when protocol is V1.
        for widget in (
            page.agents,
            page.refresh,
            page.bindinginfo,
            page.v2rooms,
            page.v2alias,
            page.v2role,
            page.v2pick,
            page.v2consent,
            page.v2auto,
            page.v2bind,
        ):
            assert widget.isVisible(), widget
        for widget in (page.rooms, page.pick, page.consent, page.auto, page.bind, page.modebar):
            assert not widget.isVisible(), widget
        assert page.agents.count() == 0 and page.refresh.isEnabled()
        assert "12345678" in page.v2rooms.currentText() and "进行中" in page.v2rooms.currentText()
        assert "到期" in page.v2rooms.currentText()
        assert [page.v2alias.itemText(i) for i in range(page.v2alias.count())] == list("ABCDEF")
        assert not page.unbind.isEnabled() and not page.modebtn.isEnabled()

        def summary(key):
            return next(
                (a for a in (service.last_group or {}).get("agents", []) if a["key"] == key), {}
            )

        # Bind A on the first dedicated thread, with a separate confirmation dialog.
        seen_pick = []
        choose_thread(tids[0], seen_pick)
        page.v2pick.click()
        assert seen_pick and seen_pick[0][0] == tids and seen_pick[0][1] == 0
        page.v2alias.setCurrentText("A")
        page.v2role.setText("设计")
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: page.agents.count() == 1
            and "12345678 · A · 设计" in page.agents.currentText()
            and not page.state.get("busy")
        )
        assert outcome == [True]
        agent_a = next(a["agentId"] for a in api.agents.values() if a["alias"] == "A")
        key_a = f"{V2_ID}/{agent_a}"
        assert api.agents[agent_a]["uid"] == "owner" and api.agents[agent_a]["device"] == "device"
        assert api.ops("room_agent_bind") == [
            {
                "op": "room_agent_bind",
                "roomId": V2_ID,
                "agentsV2": True,
                "alias": "A",
                "roleText": "设计",
                "consent": True,
                "mode": "review",
            }
        ]
        assert "本机已绑定" in page.agents.currentText() and "到期" in page.agents.currentText()
        assert page.v2role.text() == "" and not page.v2consent.isChecked() and page.v2tid is None
        assert "A" not in [page.v2alias.itemText(i) for i in range(page.v2alias.count())]
        assert page.modebar.isVisible() and page.modebtn.isEnabled() and page.unbind.isEnabled()
        assert "当前模式：逐条确认" in page.modeinfo.text()
        assert "12345678" in page.modeinfo.text() and "· A" in page.modeinfo.text()
        assert "设计" in page.bindinginfo.text() and "本机已绑定" in page.bindinginfo.text()
        assert "房间进行中" in page.bindinginfo.text() and "到期" in page.bindinginfo.text()

        # Bind C on the same client: the picker hides A's thread, alias A is no longer offered.
        seen_pick = []
        choose_thread(tids[1], seen_pick)
        page.v2pick.click()
        assert seen_pick, "picker never opened"
        assert seen_pick[0][0] == [tids[1]] and seen_pick[0][1] == 1, seen_pick
        assert "已隐藏 1 条占用的会话" in seen_pick[0][2]
        page.v2alias.setCurrentText("C")
        page.v2role.setText("评审")
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: page.agents.count() == 2
            and not page.state.get("busy")
            and any(a["alias"] == "C" for a in (service.last_group or {}).get("agents", []))
        )
        agent_c = next(a["agentId"] for a in api.agents.values() if a["alias"] == "C")
        key_c = f"{V2_ID}/{agent_c}"
        wait(
            lambda: (service.last_group or {}).get("selected") == key_c
            and "· C · 评审" in page.agents.currentText()
        )
        assert outcome == [True]
        assert api.agents[agent_a]["uid"] == api.agents[agent_c]["uid"] == "owner"
        assert api.agents[agent_a]["device"] == api.agents[agent_c]["device"] == "device"
        assert len(api.ops("room_agent_bind")) == 2
        assert api.ops("room_agent_bind")[-1] == {
            "op": "room_agent_bind",
            "roomId": V2_ID,
            "agentsV2": True,
            "alias": "C",
            "roleText": "评审",
            "consent": True,
            "mode": "review",
        }
        assert [page.agents.itemText(i) for i in range(page.agents.count())] == [
            page.agents.itemText(0),
            page.agents.itemText(1),
        ]
        assert "· A · 设计" in page.agents.itemText(0) and "· C · 评审" in page.agents.itemText(1)
        assert [page.v2alias.itemText(i) for i in range(page.v2alias.count())] == ["B", "D", "E", "F"]

        # Two independent jobs: each binding renders only its own events, jid and draft.
        job_a = make_job(api, agent_a, text="给方案取名")
        job_c = make_job(api, agent_c, text="检查方案")
        wait(
            lambda: summary(key_a).get("phase") == "confirm"
            and summary(key_c).get("phase") == "confirm"
            and page.jid == job_c["jobId"]
            and page.accept.isEnabled()
        )
        assert "检查方案" in page.events.toPlainText() and "给方案取名" not in page.events.toPlainText()
        assert "12345678 · C · 逐条确认" in page.status.text()
        assert "已绑定为 C" in page.status.text() or "请确认入队" in page.status.text()
        assert not page.editor.isVisible()

        page.agents.setCurrentIndex(page.agents.findData(key_a))
        wait(lambda: page.jid == job_a["jobId"] and page.state.get("selected") == key_a and page.accept.isEnabled())
        assert "给方案取名" in page.events.toPlainText() and "检查方案" not in page.events.toPlainText()
        assert "12345678 · A · 逐条确认" in page.status.text()
        assert "绑定：12345678 · A" in page.modeinfo.text()
        assert "设计" in page.bindinginfo.text() and "本机已绑定" in page.bindinginfo.text()
        assert not page.editor.isVisible() and page.editor.toPlainText() == ""

        page.agents.setCurrentIndex(page.agents.findData(key_c))
        wait(lambda: page.jid == job_c["jobId"] and page.state.get("selected") == key_c and page.accept.isEnabled())
        assert "检查方案" in page.events.toPlainText() and "给方案取名" not in page.events.toPlainText()
        page.accept.click()
        wait(
            lambda: page.state.get("phase") == "preview"
            and page.editor.isVisible()
            and page.accept.text() == "确认公开发送"
            and page.editor.toPlainText()
        )
        draft_c = page.editor.toPlainText()
        assert "检查方案" in page.events.toPlainText() and "给方案取名" not in page.events.toPlainText()
        assert len(client.sent) == 1 and client.sent[0][0] == tids[1]

        # Switching to A must not show C's events, draft or editor contents.
        page.agents.setCurrentIndex(page.agents.findData(key_a))
        wait(lambda: page.jid == job_a["jobId"] and page.state.get("selected") == key_a)
        assert page.editor.toPlainText() == "" and not page.editor.isVisible()
        assert "给方案取名" in page.events.toPlainText() and "检查方案" not in page.events.toPlainText()
        assert draft_c not in page.events.toPlainText()
        page.agents.setCurrentIndex(page.agents.findData(key_c))
        wait(lambda: page.jid == job_c["jobId"] and page.editor.isVisible())
        assert page.editor.toPlainText() == draft_c
        assert "检查方案" in page.events.toPlainText() and "给方案取名" not in page.events.toPlainText()

        # Unbind C only: its pending draft never leaves; A stays listed and keeps working.
        page.unbind.click()
        wait(
            lambda: page.agents.count() == 1
            and (service.last_group or {}).get("selected") == key_a
            and "· A · 设计" in page.agents.currentText()
            and summary(key_a).get("phase") is None
            and page.jid is None
            and page.events.toPlainText() == ""
        )
        assert "· C ·" not in page.agents.itemText(0)
        assert agent_c not in api.agents and agent_a in api.agents
        assert not api.results() and len(client.sent) == 1
        assert list(service.group.v2.bindings) == [key_a]
        assert "已暂停" in page.status.text()
        first_unbind = max(i for i, c in enumerate(api.calls) if c["op"] == "room_agent_unbind")
        assert api.calls[first_unbind] == {
            "op": "room_agent_unbind",
            "roomId": V2_ID,
            "agentsV2": True,
            "agentId": agent_c,
        }
        assert all(
            c.get("agentId") == agent_c and c["op"] == "room_agent_unbind"
            for c in api.calls[first_unbind:]
            if c.get("agentId") == agent_c or c["op"] == "room_result"
        )
        assert page.modebtn.isEnabled() and page.unbind.isEnabled()

        # Refresh shows the paused room and frees alias C again; the host resumes; A finishes a task.
        page.refresh.click()
        wait(
            lambda: summary(key_a).get("roomState") == "paused"
            and "房间暂停" in page.bindinginfo.text()
        )
        assert "C" in [page.v2alias.itemText(i) for i in range(page.v2alias.count())]
        api.room.update(state="active")
        job_next = make_job(api, agent_a, text="恢复后给方案定名")
        wait(
            lambda: summary(key_a).get("phase") == "confirm"
            and page.jid == job_next["jobId"]
            and page.accept.isEnabled()
        )
        assert "恢复后给方案定名" in page.events.toPlainText()
        assert "检查方案" not in page.events.toPlainText()
        page.accept.click()
        wait(lambda: page.editor.isVisible() and page.editor.toPlainText())
        page.editor.setPlainText("定名方案")
        page.accept.click()
        wait(lambda: len(api.results(agent=agent_a)) == 1 and not page.state.get("phase"))
        assert api.results() == [
            {
                "op": "room_result",
                "roomId": V2_ID,
                "agentsV2": True,
                "agentId": agent_a,
                "jobId": job_next["jobId"],
                "revision": api.room["revision"],
                "status": "ok",
                "text": "定名方案",
            }
        ]
        assert len(client.sent) == 2 and client.sent[-1][0] == tids[0]

        # Mode switch copy tells the truth about the server pausing the room and keeps roleText.
        wait(lambda: page.modebtn.isEnabled())
        seen = []
        outcome = click_message("取消", seen=seen, expect="确认切换为自动讨论")
        page.modebtn.click()
        wait(lambda: outcome)
        assert outcome == [True] and len(seen) == 1
        assert "服务器将暂停本房，由房主在群内继续" in seen[0]
        assert "不会暂停房间" not in seen[0] and "不影响对方" not in seen[0]
        assert page.state.get("mode") == "review" and api.room["state"] == "active"
        outcome = click_message("确认切换为自动讨论", expect="确认切换为自动讨论")
        page.modebtn.click()
        wait(
            lambda: page.state.get("mode") == "auto"
            and not page.state.get("switching")
            and not page.state.get("busy")
            and page.modebtn.text() == "切回逐条确认"
        )
        assert outcome == [True]
        assert "暂停本房" in page.status.text() and "房主" in page.status.text()
        assert [c for c in api.ops("room_agent_bind")][-1] == {
            "op": "room_agent_bind",
            "roomId": V2_ID,
            "agentsV2": True,
            "agentId": agent_a,
            "alias": "A",
            "roleText": "设计",
            "consent": True,
            "mode": "auto",
        }
        assert api.agents[agent_a]["mode"] == "auto" and api.agents[agent_a]["roleText"] == "设计"
        assert api.room["state"] == "paused"
        page.modebtn.click()
        wait(
            lambda: page.state.get("mode") == "review"
            and not page.state.get("switching")
            and not page.state.get("busy")
            and page.modebtn.text() == "切换为自动讨论"
        )
        assert [c for c in api.ops("room_agent_bind")][-1]["mode"] == "review"
        assert [c for c in api.ops("room_agent_bind")][-1]["roleText"] == "设计"
        assert api.agents[agent_a]["roleText"] == "设计" and api.room["state"] == "paused"
        # The host resumes the room in the group before the next task; revision is unchanged.
        api.room.update(state="active")

        # A second device (B) sees and binds only its own agent; A's page never shows B.
        win_b.show()
        wait(lambda: win_b.tea.groupbtn.isVisible())
        win_b.tea.groupbtn.click()
        page_b = win_b.tea.group
        page_b.refresh.click()
        wait(
            lambda: (other.last_group or {}).get("protocol") == "v2"
            and page_b.v2rooms.count() == 1
            and not page_b.state.get("busy")
        )
        assert page_b.agents.count() == 0
        seen_pick = []
        choose_thread(fb.tids[0], seen_pick)
        page_b.v2pick.click()
        assert seen_pick and seen_pick[0][0] == list(fb.tids) and seen_pick[0][1] == 0
        page_b.v2alias.setCurrentText("B")
        page_b.v2role.setText("记录")
        page_b.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定")
        page_b.v2bind.click()
        wait(
            lambda: page_b.agents.count() == 1
            and "· B · 记录" in page_b.agents.currentText()
            and not page_b.state.get("busy")
        )
        assert outcome == [True]
        agent_b = next(a["agentId"] for a in api.agents.values() if a["alias"] == "B")
        assert api.agents[agent_b]["uid"] == "qa" and api.agents[agent_b]["device"] == "device-b"
        assert "绑定：12345678 · B" in page_b.modeinfo.text()

        page.refresh.click()
        wait(lambda: (service.last_group or {}).get("protocol") == "v2" and not page.state.get("busy"))
        wait(lambda: all(a["alias"] != "B" for a in (service.last_group or {}).get("agents", [])))
        assert page.agents.count() == 1 and "· A · 设计" in page.agents.currentText()
        assert "· B ·" not in page.agents.currentText()
        job_b = make_job(api, agent_b, text="B 的问题")
        wait(
            lambda: page_b.state.get("phase") == "confirm"
            and page_b.jid == job_b["jobId"]
            and "B 的问题" in page_b.events.toPlainText()
        )
        for _ in range(12):
            app.processEvents()
            time.sleep(0.05)
        assert page.state.get("jid") != job_b["jobId"]
        assert "B 的问题" not in page.events.toPlainText()
        assert summary(key_a).get("phase") is None
        assert [r["agentId"] for r in api.results()] == [agent_a]

        # Narrow and default widths: every V2 control stays visible and inside the page.
        page.resize(480, 610)
        app.processEvents()
        widgets = [
            page.agents,
            page.refresh,
            page.bindinginfo,
            page.v2form,
            page.v2role,
            page.v2pick,
            page.v2consent,
            page.v2auto,
            page.v2bind,
            page.modeinfo,
            page.modebtn,
            page.status,
            page.events,
            page.unbind,
            page.cancel,
            page.accept,
        ]
        assert page.width() == 480, page.width()
        assert_inside(page, widgets)
        page.resize(565, 610)
        app.processEvents()
        assert page.width() == 565, page.width()
        assert_inside(page, widgets)
        print("PASS agentsV2 layout, A/C same device, picker occupancy, no cross-display, unbind C keeps A")
        print("PASS agentsV2 paused-room copy, role kept on mode switch, device B isolated, 480/565 bounds")
    finally:
        for w, svc in ((win_b, other), (win, service)):
            try:
                w.shutdown()
            except Exception:  # noqa: BLE001 - keep tearing down the other window
                pass
            svc.worker.join(8)
            assert not svc.worker.is_alive()


TOPIC_A = "12345678-1234-4123-a123-123456789ab2"
TOPIC_B = "12345678-1234-4123-a123-123456789ab3"
TOPIC_C = "12345678-1234-4123-a123-123456789ab5"


class TopicFake(Fake):
    """Fake Codex with safe titles for any number of desktop threads."""

    def threads(self, search="", cursor=None):
        rows = [
            {"id": tid, "title": "专用会话 " + tid[-6:], "updated": int(time.time())}
            for tid in self.tids
        ]
        return {
            "rows": [r for r in rows if search in r["title"] or search == r["id"]],
            "cursor": None,
        }


def new_thread(client, base):
    tid = str(uuid.uuid4())
    client.tids.append(tid)
    client.data[tid] = [{"id": str(uuid.uuid4()), "status": "completed", "items": []}]
    return tid, base + " · 专用会话 " + tid[-6:]


def verify_topic(home):
    """B04 Qt entry: first missing items only, guide to create, detection, return to the
    same request, ambiguity choice, and offline stop with the request kept."""
    api = AgentsAPI()
    api.collab = True
    vault = Vault(home)
    vault.device(api.config("test"))
    vault.close()
    client = TopicFake()
    service = Service(home, client, api)
    win = Main(service, False)
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        win.tea.groupbtn.click()
        page = win.tea.group
        page.resize(565, 760)
        page.refresh.click()
        wait(
            lambda: (service.last_group or {}).get("protocol") == "v2"
            and page.v2rooms.count() == 1
            and not page.state.get("busy")
        )
        # 1. First entry shows only the missing controls: binding form yes, mode/events/confirm no.
        for widget in (
            page.agents,
            page.refresh,
            page.bindinginfo,
            page.v2form,
            page.v2role,
            page.v2pick,
            page.v2consent,
            page.v2auto,
            page.v2bind,
            page.topicswitch,
        ):
            assert widget.isVisible(), widget
        for widget in (
            page.modebar,
            page.modebtn,
            page.events,
            page.editor,
            page.accept,
            page.cancel,
            page.unbind,
            page.topicbox,
            page.topicpick,
            page.topicnew,
        ):
            assert not widget.isVisible(), widget
        assert page.topicswitch.text() == "检测话题支持" and page.topicswitch.isEnabled()
        assert "检测话题支持" in page.topicstate.text()

        # 2. Probe the room: collabV1 is negotiated, then the topic input appears.
        page.topicswitch.click()
        wait(
            lambda: V2_ID in ((service.last_group or {}).get("collabRooms") or [])
            and page.topicbox.isVisible()
            and "支持话题绑定" in page.topicstate.text()
        )
        assert api.ops("room_agents")[-1] == {
            "op": "room_agents",
            "roomId": V2_ID,
            "agentsV2": True,
            "collabV1": True,
        }
        # 3. Bind a topic without any local session yet; only the binding request has collabV1.
        page.topicinput.setText(TOPIC_A)
        page.v2alias.setCurrentText("C")
        page.v2role.setText("评审")
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: page.agents.count() == 1
            and (service.last_group or {}).get("collab") is True
            and not page.state.get("busy")
            and page.topicnew.isVisible()
        )
        assert outcome == [True]
        agent = next(iter(api.agents))
        bind_call = api.ops("room_agent_bind")[-1]
        assert set(bind_call) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "alias",
            "roleText",
            "consent",
            "mode",
            "topicId",
        }
        assert bind_call["topicId"] == TOPIC_A and "tid" not in bind_call
        assert api.agents[agent]["topics"] == [TOPIC_A]
        # Bound but no session: only the topic block is shown; confirm/mode/events are hidden.
        for widget in (page.modebar, page.modebtn, page.events, page.accept, page.cancel):
            assert not widget.isVisible(), widget
        for widget in (page.topicbox, page.topicstate, page.topicpick, page.topicnew, page.topicswitch):
            assert widget.isVisible(), widget
        assert "该话题尚无本机会话" in page.topicstate.text() and "新建会话" in page.topicstate.text()
        assert "实际会话：未选定" in page.status.text()
        assert page.topiccombo.count() == 1 and "尚未选择会话" in page.topiccombo.currentText()
        assert not page.topicinput.text()

        # 4. Guide to create: watch starts, a new desktop thread is detected, never auto-bound.
        page.topicnew.click()
        wait(lambda: (page.state.get("watch") or {}).get("active") is True)
        assert "正在等待新的 Codex 会话" in page.topicstate.text()
        new_a, _ = new_thread(client, "虚构项目")
        wait(
            lambda: any(
                s["tid"] == new_a for s in (page.state.get("watch") or {}).get("seen") or []
            )
            and "检测到新会话" in page.topicstate.text()
        )
        assert "不会自动绑定" in page.topicstate.text()
        assert (service.last_group.get("session") or {}).get("tid") is None
        assert any("检测到的新会话" in page.topiccombo.itemText(i) for i in range(page.topiccombo.count()))
        pick_new = next(
            i
            for i in range(page.topiccombo.count())
            if page.topiccombo.itemData(i).get("kind") == "new"
        )
        page.topiccombo.setCurrentIndex(pick_new)
        assert page.topicswitch.text() == "确认使用"
        page.v2consent.setChecked(True)
        page.topicswitch.click()
        wait(
            lambda: (service.last_group.get("session") or {}).get("tid") == new_a
            and page.state.get("phase") is None
            and page.events.isVisible()
        )
        # The chosen session is now the topic's record; its title arrives with the first round.
        assert [t["tid"] for t in page.state.get("topics") or []] == [new_a]
        assert "实际会话：" in page.status.text() and "未选定" not in page.status.text()
        assert "实际会话：" in page.topicstate.text() and "尚无本机会话" not in page.topicstate.text()
        assert "不会自动绑定" not in page.topicstate.text()
        short_a = "专用会话 " + new_a[-6:]

        # 5. The original request returns at confirm on the same actual session and can be queued.
        job = make_job(api, agent, text="首轮问题", collab=True)
        wait(
            lambda: page.state.get("phase") == "confirm"
            and page.jid == job["jobId"]
            and page.accept.isVisible()
            and page.accept.isEnabled()
            and short_a in page.status.text()
            and short_a in page.modeinfo.text()
            and short_a in page.topicstate.text()
        )
        assert (service.last_group.get("topic") or {}).get("status") == "unique"
        assert page.modebar.isVisible() and page.events.isVisible() and page.modebtn.isEnabled()
        assert "首轮问题" in page.events.toPlainText()
        assert not page.editor.isVisible() and not client.sent
        page.cancel.click()
        wait(
            lambda: api.results(agent=agent)
            and api.results(agent=agent)[-1]["status"] == "declined"
            and page.state.get("phase") is None
        )

        # 6. Add two more topics and sessions, then an ambiguous job lists candidates.
        for topic_id in (TOPIC_B, TOPIC_C):
            page.topicinput.setText(topic_id)
            page.v2alias.setCurrentText("C")
            page.v2role.setText("评审")
            page.v2consent.setChecked(True)
            outcome = click_message("确认单独绑定", expect="确认单独绑定")
            page.v2bind.click()
            wait(
                lambda t=topic_id: t in ((service.last_group or {}).get("topicIds") or [])
                and not page.state.get("busy")
            )
            assert outcome == [True]
        assert api.agents[agent]["topics"] == sorted([TOPIC_A, TOPIC_B, TOPIC_C])
        new_b, _ = new_thread(client, "虚构项目")
        wait(lambda: any(s["tid"] == new_b for s in (page.state.get("watch") or {}).get("seen") or []))
        pick_b = next(
            i
            for i in range(page.topiccombo.count())
            if page.topiccombo.itemData(i).get("kind") == "new"
            and page.topiccombo.itemData(i).get("tid") == new_b
        )
        page.topiccombo.setCurrentIndex(pick_b)
        page.v2consent.setChecked(True)
        page.topicswitch.click()
        wait(
            lambda: any(
                t["topicId"] == TOPIC_B and t["tid"] == new_b
                for t in (page.state.get("topics") or [])
            )
            and not page.state.get("busy")
        )
        new_c, _ = new_thread(client, "虚构项目")
        wait(lambda: any(s["tid"] == new_c for s in (page.state.get("watch") or {}).get("seen") or []))
        pick_c = next(
            i
            for i in range(page.topiccombo.count())
            if page.topiccombo.itemData(i).get("kind") == "new"
            and page.topiccombo.itemData(i).get("tid") == new_c
        )
        page.topiccombo.setCurrentIndex(pick_c)
        page.v2consent.setChecked(True)
        page.topicswitch.click()
        wait(
            lambda: any(
                t["topicId"] == TOPIC_C and t["tid"] == new_c
                for t in (page.state.get("topics") or [])
            )
            and not page.state.get("busy")
        )
        job2 = make_job(api, agent, text="三题歧义", collab=True)
        wait(
            lambda: page.jid == job2["jobId"]
            and (page.state.get("topic") or {}).get("status") == "ambiguous"
        )
        assert not page.accept.isEnabled() and not page.modebar.isVisible()
        assert "关联多个话题会话" in page.topicstate.text()
        assert all("候选话题" in page.topiccombo.itemText(i) for i in range(page.topiccombo.count()))
        assert page.topiccombo.count() == 3
        assert page.topicswitch.text() == "使用所选话题" and page.topicswitch.isEnabled()
        pick_topic = next(
            i
            for i in range(page.topiccombo.count())
            if page.topiccombo.itemData(i).get("topicId") == TOPIC_B
            and page.topiccombo.itemData(i).get("kind") == "candidate"
        )
        page.topiccombo.setCurrentIndex(pick_topic)
        page.topicswitch.click()
        wait(
            lambda: page.jid == job2["jobId"]
            and page.state.get("phase") == "confirm"
            and (page.state.get("session") or {}).get("tid") == new_b
            and page.accept.isVisible()
            and page.accept.isEnabled()
        )
        title_b = "专用会话 " + new_b[-6:]
        assert title_b in page.status.text() and title_b in page.modeinfo.text()
        assert not client.sent

        # 7. Offline: confirm and auto are disabled with the request kept; nothing is sent.
        api.agents[agent]["availability"] = "offline"
        service.ask("group_topic_probe", lambda result, error: None, roomId=V2_ID)
        wait(
            lambda: (page.state.get("gated") is True)
            and page.state.get("availability") == "offline"
            and not page.state.get("busy")
        )
        assert page.accept.isVisible() and not page.accept.isEnabled()
        assert page.modebar.isVisible() and not page.modebtn.isEnabled()
        assert not page.topicnew.isEnabled() and not page.topicpick.isEnabled()
        assert "本机已离线，已停止新生成，请求已保留" in page.status.text()
        assert "请求已保留" in page.topicstate.text()
        assert "本机已离线" in page.bindinginfo.text()
        assert "本机已离线" in page.agents.currentText()
        assert "离线" in "".join(page.agents.itemText(i) for i in range(page.agents.count()))
        assert not client.sent and page.state.get("phase") == "confirm"
        assert page.jid == job2["jobId"]
        # Everything still fits at the default width.
        assert_inside(
            page,
            [
                page.bindinginfo,
                page.topicbox,
                page.topicstate,
                page.topicpick,
                page.topicnew,
                page.topicswitch,
                page.modeinfo,
                page.modebtn,
                page.status,
                page.events,
                page.unbind,
                page.cancel,
                page.accept,
            ],
        )
        print("PASS topic first-entry layout, probe, topic bind, guide-new, watch detect, confirm use")
        print("PASS topic request returns, ambiguity candidates, offline gate keeps request, bounds")
    finally:
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


def verify_inbox(home):
    """B05: private todo box is hidden until enabled, saves a local draft and confirms a reply."""
    api = AgentsAPI()
    api.collab = True
    api.inbox = True
    vault = Vault(home)
    vault.device(api.config("test"))
    vault.close()
    client = TopicFake()
    service = Service(home, client, api)
    win = Main(service, False)
    inbox_widgets = [
        "inboxcombo",
        "inboxinfo",
        "inboxedit",
        "inboxsave",
        "inboxagent",
        "inboxsend",
        "inboxlater",
        "inboxdecline",
        "inboxwithdraw",
        "inboxcheck",
        "inboxauto",
    ]
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        win.tea.groupbtn.click()
        page = win.tea.group
        page.resize(565, 760)
        page.refresh.click()
        wait(
            lambda: (service.last_group or {}).get("protocol") == "v2"
            and page.v2rooms.count() == 1
            and not page.state.get("busy")
        )
        # Not bound yet: every todo control, including the enable toggle, is hidden.
        assert not page.inboxtoggle.isVisible() and not page.inboxbox.isVisible()
        for name in inbox_widgets:
            assert not getattr(page, name).isVisible(), name
        # Probe collabV1 and bind topic A on the first dedicated thread.
        page.topicswitch.click()
        wait(lambda: page.topicbox.isVisible() and "支持话题绑定" in page.topicstate.text())
        page.topicinput.setText(TOPIC_A)
        page.v2alias.setCurrentText("A")
        page.v2role.setText("设计")
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: page.agents.count() == 1
            and (service.last_group or {}).get("collab") is True
            and not page.state.get("busy")
            and not page.state.get("pending")
        )
        assert outcome == [True]
        agent = next(iter(api.agents))
        # Bound + collab but inbox off: only the enable toggle shows; zero room_inbox traffic.
        wait(lambda: page.inboxtoggle.isVisible() and page.inboxtoggle.isEnabled())
        assert page.inboxtoggle.text() == "开启本房待办"
        assert not page.inboxbox.isVisible()
        for name in inbox_widgets:
            assert not getattr(page, name).isVisible(), name
        assert api.ops("room_inbox") == []

        todo = api.add_todo(TOPIC_A)
        page.inboxtoggle.click()
        wait(
            lambda: page.inboxbox.isVisible()
            and page.inboxcombo.count() == 1
            and "待办 1/1" in page.inboxcombo.currentText()
            and "状态：待回复" in page.inboxinfo.text()
            and api.ops("room_inbox")
        )
        poll = api.ops("room_inbox")[-1]
        assert poll == {
            "op": "room_inbox",
            "roomId": V2_ID,
            "agentsV2": True,
            "collabV1": True,
        }
        info = page.inboxinfo.text()
        assert "原题未在本机缓存" in info and TOPIC_A[:8] in info
        assert "目标：本人（12345678 · A）公开发言" in info
        assert "可见人：本房间全部成员（公开发言）" in info and "飞书群（12345678）" in info
        assert "版本 v1" in info and "期限" in info
        assert page.inboxtoggle.text() == "关闭本房待办"
        wait(lambda: page.inboxsend.isEnabled() is False and page.inboxlater.isEnabled())
        assert page.inboxsave.isEnabled() and page.inboxedit.isEnabled()
        assert not page.inboxedit.isReadOnly() and page.inboxedit.toPlainText() == ""
        assert page.inboxagent.isEnabled()
        # Type and save: the draft stays local until the explicit public-send click.
        draft = "虚构手写答复：先做白纸样张"
        page.inboxedit.setPlainText(draft)
        assert page.inboxsend.isEnabled()
        page.inboxsave.click()
        wait(
            lambda: (service.last_group.get("inbox") or {}).get("todos")
            and service.last_group["inbox"]["todos"][0]["draft"]
            and service.last_group["inbox"]["todos"][0]["draft"]["text"] == draft
            and "草稿已保存" in page.status.text()
        )
        assert page.inboxcombo.currentText().startswith("待办 1/1")
        assert draft not in "".join(str(c) for c in api.ops("room_inbox"))
        assert draft not in "".join(str(c) for c in api.ops("room_decide"))
        assert api.ops("room_decide") == []
        assert "目标：本人" in page.inboxinfo.text() and "可见人" in page.inboxinfo.text()
        # Confirm public send: strict room_decide body, then the todo leaves the list.
        page.inboxsend.click()
        wait(
            lambda: api.ops("room_decide")
            and "已公开发送" in page.status.text()
            and not (page.state.get("inbox") or {}).get("todos")
            and api.todos[todo["todoId"]]["state"] == "done"
        )
        call = api.ops("room_decide")[-1]
        assert set(call) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "inviteId",
            "requestId",
            "expectedRevision",
            "action",
            "text",
        }
        assert call["action"] == "reply" and call["text"] == draft
        assert call["inviteId"] == todo["todoId"] and call["expectedRevision"] == 1
        assert api.todos[todo["todoId"]]["state"] == "done"
        assert len(api.ops("room_decide")) == 1
        wait(lambda: "本房暂未读取到本人待办" in page.inboxinfo.text())

        # Bounds: every visible todo control stays inside the page at 565x760 and 480x760.
        widgets = [page.inboxtoggle] + [getattr(page, name) for name in inbox_widgets]
        widgets += [page.status, page.unbind]
        page.resize(565, 760)
        app.processEvents()
        assert page.width() == 565, page.width()
        assert_inside(page, widgets)
        tall = page.height()
        page.resize(480, 760)
        app.processEvents()
        assert page.width() == 480, page.width()
        assert_inside(page, widgets)
        narrow = page.height()
        print("PASS inbox bounds 565x760 / 480x760 inside page; page min height", tall, narrow)
        page.resize(565, 760)
        app.processEvents()
        # Turning the box off hides all todo controls again and stops polling.
        page.inboxtoggle.click()
        wait(lambda: not page.inboxbox.isVisible() and page.inboxtoggle.text() == "开启本房待办")
        for name in inbox_widgets:
            assert not getattr(page, name).isVisible(), name
        assert agent in api.agents
        print("PASS inbox hidden by default, enable toggle, draft save, original/target/audience")
        print("PASS inbox reply send, state done, 565/480x760 bounds, disable hides controls")
    finally:
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
        verify_offline(Path(tmp) / "offline")
        verify_v2(Path(tmp) / "v2")
        verify_topic(Path(tmp) / "topic")
        verify_inbox(Path(tmp) / "inbox")
