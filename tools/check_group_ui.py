"""Exercise the real service and dialog with offline HTTP and Codex doubles."""

import json
import os
import re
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
from test_work_client import (
    FIXTURE,
    ROOM,
    SUMMARY,
    TASK,
    TASK2,
    TURN_TEXT,
    FakeTaskAPI,
)

from xinghuan import work_client as wc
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


def verify_report(home):
    """C03: progress report box is off by default, previews first and sends only on confirm."""
    api = AgentsAPI()
    api.collab = True
    api.reports = True
    vault = Vault(home)
    vault.device(api.config("test"))
    vault.close()
    client = TopicFake()
    secret = "虚构私稿哨兵：茶室折页要用米白宣纸"
    path_text = "C:\\Users\\fixture\\private\\notes.txt"
    cred_text = "Bearer sk-fixturesecret0001"
    client.data[client.tids[0]] = [
        {
            "id": str(uuid.uuid4()),
            "status": "completed",
            "items": [
                {
                    "type": "agentMessage",
                    "phase": "final_answer",
                    "text": secret + " " + path_text + " " + cred_text,
                }
            ],
        }
    ]
    service = Service(home, client, api)
    win = Main(service, False)
    report_widgets = [
        "reportcombo",
        "reporttodos",
        "reportstate",
        "reportinfo",
        "reporttarget",
        "reportphase",
        "reportbasis",
        "reportoutcomes",
        "reportblockers",
        "reporttime",
        "reportpreview",
        "reportconsent",
        "reportsave",
        "reportreject",
        "reportconfirm",
        "reportreconcile",
        "reportmode",
        "reportmodeapply",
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
        assert not page.reporttoggle.isVisible() and not page.reportbox.isVisible()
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
        # Bind the topic's actual local thread (existing dedicated session) so reports can be verified.
        tid = client.tids[0]
        seen_pick = []
        choose_thread(tid, seen_pick)
        page.topicpick.click()
        assert seen_pick, "picker never opened"
        wait(lambda: page.topicswitch.isEnabled() and page.topicswitch.text() == "确认使用")
        page.v2consent.setChecked(True)
        page.topicswitch.click()
        wait(
            lambda: any(
                t["topicId"] == TOPIC_A and t["tid"] == tid
                for t in (page.state.get("topics") or [])
            )
            and (service.last_group.get("session") or {}).get("tid") == tid
            and not page.state.get("busy")
        )
        # Bound + collab, report off: only the toggle shows, and zero room_report_* traffic.
        wait(lambda: page.reporttoggle.isVisible() and page.reporttoggle.isEnabled())
        assert page.reporttoggle.text() == "开启本房进展汇报"
        assert not page.reportbox.isVisible()
        for name in report_widgets:
            assert not getattr(page, name).isVisible(), name
        assert api.report_calls() == []
        assert page.inboxtoggle.isVisible()

        rid = api.add_report(TOPIC_A, agent_id=agent, mode="review", trigger="on_result", audience="group")
        page.reporttoggle.click()
        wait(
            lambda: page.reportbox.isVisible()
            and page.reportcombo.count() == 1
            and (service.last_group.get("report") or {}).get("detail") is not None
            and page.reportsave.isEnabled()
            and not page.reportconfirm.isEnabled()
        )
        gets = api.ops("room_report_get")
        assert gets and gets[0] == {
            "op": "room_report_get",
            "roomId": V2_ID,
            "agentsV2": True,
            "collabV1": True,
        }
        assert page.reporttoggle.text() == "关闭本房进展汇报"
        for name in report_widgets:
            assert getattr(page, name).isVisible(), name
        title = "专用会话 " + client.tids[0][-6:]
        info = page.reportinfo.text()
        assert "话题 " + TOPIC_A[:8] in info and "Agent A" in info and title in info
        assert "实际线程：" + title in info and "仅本机显示，不回传" in info
        assert "群/房间 12345678" in info
        assert "到期 " in info and "有效到期 " in info and "策略 v1" in info
        assert "约定：先预览 · 完成时 · 受众 group · 需本人确认" in info
        assert "上次已确认：尚无已确认记录" in info
        assert "核实：已核实来源与当前线程" in info
        limits = (
            "本机不读取会话正文；没有可靠的阶段信号，进展与完成须由本人手动更新；"
            "普通轮次结束不等于工作完成"
        )
        assert "限制：" + limits in info
        combo = page.reportcombo.currentText()
        assert "汇报 37345678" in combo and "先预览" in combo and "需本人确认" in combo
        assert "v1" in combo and "到期" in combo
        assert "暂无待审结论" in page.reportstate.text()
        assert page.reportpreview.toPlainText() == ""
        assert page.reportsave.isEnabled() and not page.reportreject.isEnabled()
        assert not page.reportconfirm.isEnabled() and not page.reportreconcile.isEnabled()
        assert not page.reportplaninfo.isVisible() and not page.reportplanconfirm.isVisible()
        assert page.reportmode.isEnabled() and page.reportmodeapply.isEnabled()
        assert not page.reportconsent.isChecked() and not page.reportconsent.isEnabled()

        # Save once: local todo and local preview only, zero submit/decide traffic.
        target1 = "整理茶室折页说明"
        page.reporttarget.setText(target1)
        page.reportoutcomes.setPlainText("完成折页样张")
        page.reportblockers.setPlainText("等待米白宣纸")
        page.reportphase.setCurrentIndex(page.reportphase.findData("started"))
        app.processEvents()
        assert not page.reportconfirm.isEnabled()
        page.reportsave.click()
        preview = "【进度：已开始】\n整理茶室折页说明\n· 成果：完成折页样张\n· 阻塞：等待米白宣纸"
        wait(
            lambda: page.reportpreview.toPlainText() == preview
            and page.reporttodos.count() == 1
            and "待审结论 v1（原工作版本）" in page.reporttodos.currentText()
            and not page.state.get("busy")
            and not page.state.get("pending")
        )
        assert api.ops("room_report_submit") == [] and api.ops("room_report_decide") == []
        assert api.ops("room_report_receipt") == []
        assert "待审结论（原工作版本 v1）" in page.reportstate.text()
        assert "待确认" in page.reporttodos.currentText()
        assert page.reportreject.isEnabled() and not page.reportconfirm.isEnabled()
        assert not page.reportconsent.isChecked() and page.reportconsent.isEnabled()
        assert "更新时间：" in page.reporttime.text() and "已修改" not in page.reporttime.text()
        outside = {k: v for k, v in (service.last_group or {}).items() if k != "report"}
        assert target1 not in str(outside) and "完成折页样张" not in str(outside)
        assert target1 not in str(api.report_calls()) and "完成折页样张" not in str(api.report_calls())
        assert secret not in str(api.report_calls()) and path_text not in str(api.report_calls())
        assert cred_text not in str(api.report_calls()) and client.tids[0] not in str(api.report_calls())
        assert message_safe(page, secret, path_text, cred_text)

        # An unsaved edit blocks confirm even after ticking consent; saving keeps version 1.
        page.reporttarget.setText(target1 + "草稿")
        app.processEvents()
        assert "已修改" in page.reporttime.text()
        page.reportconsent.setChecked(True)
        assert not page.reportconfirm.isEnabled()
        page.reporttarget.setText(target1)
        page.reportoutcomes.setPlainText("完成折页样张\n完成配色样张")
        page.reportsave.click()
        wait(
            lambda: "· 成果：完成配色样张" in page.reportpreview.toPlainText()
            and page.reportpreview.toPlainText().startswith("【进度：已开始】\n" + target1)
            and page.reporttodos.count() == 1
            and "待审结论 v1（原工作版本）" in page.reporttodos.currentText()
            and not page.state.get("busy")
        )
        assert api.ops("room_report_submit") == [] and api.ops("room_report_decide") == []
        assert not page.reportconsent.isChecked()

        # Reject: the todo stays as rejected metadata with no submit and no auto retry.
        page.reportreject.click()
        wait(
            lambda: "已拒发" in page.reporttodos.currentText()
            and "已拒发，可修改后重新保存为新版本" in page.reportstate.text()
            and page.reportpreview.toPlainText() == "该版本已拒发，无预览（不会自动重试）"
            and not page.state.get("busy")
        )
        assert api.ops("room_report_submit") == [] and api.ops("room_report_decide") == []
        assert not page.reportconfirm.isEnabled() and not page.reportreject.isEnabled()

        # Editing after a rejection bumps to a new work version; the old todo is kept as stale.
        page.reportoutcomes.setPlainText("完成折页样张")
        page.reportblockers.setPlainText("")
        page.reportsave.click()
        wait(
            lambda: page.reporttodos.count() == 2
            and "待审结论 v2（原工作版本）" in page.reporttodos.currentText()
            and "【进度：已开始】" in page.reportpreview.toPlainText()
            and not page.state.get("busy")
        )
        todo_texts = [page.reporttodos.itemText(i) for i in range(page.reporttodos.count())]
        assert any("已被新工作版本取代" in t for t in todo_texts), todo_texts
        assert any("已拒发" in t for t in todo_texts), todo_texts
        assert api.ops("room_report_submit") == [] and api.ops("room_report_decide") == []

        # Review (default): editing in place stays on version 2, still zero submit.
        page.reporttarget.setText("整理茶室折页说明第二版")
        app.processEvents()
        page.reportsave.click()
        wait(
            lambda: "整理茶室折页说明第二版" in page.reportpreview.toPlainText()
            and page.reporttodos.count() == 2
            and "待审结论 v2（原工作版本）" in page.reporttodos.currentText()
            and "待确认" in page.reporttodos.currentText()
            and not page.state.get("busy")
        )
        assert api.ops("room_report_submit") == [] and not page.reportconfirm.isEnabled()
        page.reportconsent.setChecked(True)
        app.processEvents()
        assert page.reportconfirm.isEnabled()
        # Confirming without ticking the box never opens the dialog or sends anything.
        api.report_deliver = True
        outcome = click_message("确认分享这一条", expect="确认分享这一条")
        page.reportconfirm.click()
        wait(lambda: outcome and len(api.ops("room_report_submit")) == 1)
        assert outcome == [True]
        wait(
            lambda: ((service.last_group.get("report") or {}).get("detail") or {}).get("lastConfirmed")
            and "已确认发送" in page.reporttodos.currentText()
            and "上次已确认：已开始" in page.reportinfo.text()
            and not page.state.get("busy")
        )
        subs = api.ops("room_report_submit")
        assert len(subs) == 1
        body = subs[0]
        assert set(body) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "artifactVersion",
            "occurredAt",
            "summary",
            "manualApproval",
        }
        assert body["op"] == "room_report_submit" and body["roomId"] == V2_ID
        assert body["agentsV2"] is True and body["collabV1"] is True
        assert body["reportId"] == rid and body["policyVersion"] == 1
        assert body["artifactVersion"] == 2 and body["phase"] == "started"
        assert "terminalBasis" not in body
        assert body["manualApproval"] == {"artifactVersion": 2, "consent": True}
        assert body["summary"] == {"heading": "整理茶室折页说明第二版", "bullets": ["成果：完成折页样张"]}
        assert type(body["occurredAt"]) is int and body["occurredAt"] > 0
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,128}", body["sourceEventId"])
        assert "轮次 1" in page.reportinfo.text() and "版本 v2" in page.reportinfo.text()
        assert "该版本已确认发送" in page.reportstate.text()
        assert not page.reportconfirm.isEnabled() and not page.reportreject.isEnabled()
        assert api.report_rows[rid]["mode"] == "review" and api.report_rows[rid]["policyVersion"] == 1
        for _ in range(6):
            app.processEvents()
            time.sleep(0.05)
        assert len(api.ops("room_report_submit")) == 1

        # A manual one-off share never restores long-running push: saving again only queues locally.
        page.reporttarget.setText("整理茶室折页说明第三版")
        app.processEvents()
        page.reportsave.click()
        wait(
            lambda: "整理茶室折页说明第三版" in page.reportpreview.toPlainText()
            and page.reporttodos.count() == 3
            and "待审结论 v3（原工作版本）" in page.reporttodos.currentText()
            and "已保存为本机待办（不发送）" in page.status.text()
            and not page.state.get("busy")
        )
        assert len(api.ops("room_report_submit")) == 1
        assert "待审结论（原工作版本 v3）" in page.reportstate.text()

        # Widening the agreement needs the server plan and the owner's own confirmation.
        api.report_widen = True
        page.reportmode.setCurrentIndex(page.reportmode.findData("final"))
        page.reportmodeapply.click()
        wait(
            lambda: page.reportplaninfo.isVisible()
            and "待确认方案" in page.reportplaninfo.text()
            and "扩大自动分享" in page.reportplaninfo.text()
            and page.reportplanconfirm.isEnabled()
            and page.reportplanwithdraw.isEnabled()
            and not page.state.get("busy")
        )
        assert "扩大自动分享需本人确认" in page.reportstate.text()
        decides = api.ops("room_report_decide")
        assert len(decides) == 1
        upd = decides[0]
        assert set(upd) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "requestId",
            "expectedVersion",
            "decision",
            "mode",
            "trigger",
        }
        assert upd["decision"] == "update" and upd["mode"] == "final" and upd["trigger"] == "on_result"
        assert upd["expectedVersion"] == 1 and upd["reportId"] == rid and upd["roomId"] == V2_ID
        assert re.fullmatch(r"[A-Za-z0-9_-]{8,128}", upd["requestId"])
        assert api.report_rows[rid]["mode"] == "review" and api.report_rows[rid]["policyVersion"] == 1
        plan_id = api.report_rows[rid]["pending"]["planId"]
        page.reportplanwithdraw.click()
        wait(
            lambda: not page.reportplaninfo.isVisible()
            and len(api.ops("room_report_decide")) == 2
            and not page.state.get("busy")
        )
        wd = api.ops("room_report_decide")[-1]
        assert set(wd) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "requestId",
            "expectedVersion",
            "decision",
            "planId",
        }
        assert wd["decision"] == "withdraw" and wd["planId"] == plan_id and wd["expectedVersion"] == 1
        assert "pending" not in api.report_rows[rid]
        page.reportmode.setCurrentIndex(page.reportmode.findData("final"))
        page.reportmodeapply.click()
        wait(
            lambda: ((service.last_group.get("report") or {}).get("detail") or {}).get("mode") == "final"
            and "仅完成" in page.reportinfo.text()
            and api.report_rows[rid]["mode"] == "final"
            and not page.state.get("busy")
        )
        assert len(api.ops("room_report_decide")) == 3
        assert api.report_rows[rid]["publication"]["outbound"] == "allowed"
        assert api.report_rows[rid]["policyVersion"] == 2
        assert api.ops("room_report_decide")[-1]["expectedVersion"] == 1
        assert "汇报策略已变化，请刷新后重新确认" in page.reportstate.text()
        assert not page.reportconfirm.isEnabled()

        # Final-only: re-saving the same progress adopts policy v2 and still sends nothing.
        page.reportsave.click()
        wait(
            lambda: ((service.last_group.get("report") or {}).get("detail") or {}).get("policyStale")
            is False
            and not page.state.get("busy")
            and not page.state.get("pending")
        )
        assert len(api.ops("room_report_submit")) == 1
        assert "仅完成" in (page.reportinfo.text())

        # Only the owner marking terminal sends the single automatic terminal submission.
        page.reportphase.setCurrentIndex(page.reportphase.findData("terminal"))
        app.processEvents()
        assert page.reportbasis.isEnabled()
        page.reportbasis.setCurrentIndex(page.reportbasis.findData("result"))
        page.reportsave.click()
        wait(
            lambda: len(api.ops("room_report_submit")) == 2
            and "【结果】" in page.reportpreview.toPlainText()
            and "已确认发送" in page.reporttodos.currentText()
            and not page.state.get("busy")
        )
        late = api.ops("room_report_submit")[-1]
        assert set(late) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "sourceEventId",
            "policyVersion",
            "phase",
            "terminalBasis",
            "artifactVersion",
            "occurredAt",
            "summary",
        }
        assert late["phase"] == "terminal" and late["terminalBasis"] == "result"
        assert late["policyVersion"] == 2 and late["artifactVersion"] == 3
        assert late["summary"] == {
            "heading": "整理茶室折页说明第三版",
            "bullets": ["成果：完成折页样张"],
        }
        assert late["sourceEventId"] != body["sourceEventId"]
        assert api.report_rows[rid]["_phase"] == "terminal"
        assert "上次已确认：已完成" in page.reportinfo.text()
        assert page.reportphase.currentData() == "terminal"

        # Back to preview-first, then a lost submit response: only reconcile by the original id.
        page.reportmode.setCurrentIndex(page.reportmode.findData("review"))
        page.reportmodeapply.click()
        wait(
            lambda: api.report_rows[rid]["mode"] == "review"
            and api.report_rows[rid]["publication"]["outbound"] == "review"
            and ((service.last_group.get("report") or {}).get("detail") or {}).get("mode") == "review"
            and not page.state.get("busy")
        )
        page.reportphase.setCurrentIndex(page.reportphase.findData("progress"))
        page.reporttarget.setText("整理茶室折页说明第四版")
        page.reportoutcomes.setPlainText("补充纸样对比")
        page.reportblockers.setPlainText("")
        app.processEvents()
        assert not page.reportbasis.isEnabled()
        page.reportsave.click()
        wait(
            lambda: "整理茶室折页说明第四版" in page.reportpreview.toPlainText()
            and "【进度】" in page.reportpreview.toPlainText()
            and page.reporttodos.count() == 4
            and "待审结论 v4（原工作版本）" in page.reporttodos.currentText()
            and not page.state.get("busy")
        )
        assert len(api.ops("room_report_submit")) == 2
        page.reportconsent.setChecked(True)
        app.processEvents()
        assert page.reportconfirm.isEnabled()
        api.report_deliver = False
        api.report_lose_submit = True
        outcome = click_message("确认分享这一条", expect="确认分享这一条")
        page.reportconfirm.click()
        wait(
            lambda: outcome
            and len(api.ops("room_report_submit")) == 3
            and ((service.last_group.get("report") or {}).get("detail") or {}).get("hasUnknown") is True
            and "待核对" in page.reportstate.text()
            and "核对原提交" in page.reportstate.text()
            and page.reportreconcile.isEnabled()
            and not page.state.get("busy")
        )
        assert outcome == [True]
        lost = api.ops("room_report_submit")[-1]
        assert lost["artifactVersion"] == 4 and "manualApproval" in lost
        assert lost["manualApproval"] == {"artifactVersion": 4, "consent": True}
        assert not page.reportconfirm.isEnabled()
        expected_receipt = {
            "op": "room_report_receipt",
            "roomId": V2_ID,
            "agentsV2": True,
            "collabV1": True,
            "reportId": rid,
            "sourceEventId": lost["sourceEventId"],
        }
        before_receipt = len(api.ops("room_report_receipt"))
        before_submit = len(api.ops("room_report_submit"))
        page.reportreconcile.click()
        wait(lambda: len(api.ops("room_report_receipt")) > before_receipt and not page.state.get("busy"))
        receipts = api.ops("room_report_receipt")
        assert receipts and all(call == expected_receipt for call in receipts), receipts
        assert len(api.ops("room_report_submit")) == before_submit
        assert "上次提交结果待核对" in page.reportstate.text()

        # Bounds: every visible report control stays inside the page at 565x760 and 480x760.
        widgets = [page.reporttoggle] + [getattr(page, name) for name in report_widgets]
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
        print("PASS report bounds 565x760 / 480x760 inside page; page min height", tall, narrow)
        page.resize(565, 760)
        app.processEvents()

        # Stopping the agreement is a decide stop only: no pause/unbind, work keeps running.
        outcome = click_message("确认关闭汇报", expect="确认关闭汇报")
        page.reportmode.setCurrentIndex(page.reportmode.findData("off"))
        page.reportmodeapply.click()
        wait(
            lambda: outcome
            and api.report_rows[rid]["mode"] == "off"
            and api.report_rows[rid]["publication"]["outbound"] == "stopped"
            and "约定已停发（停止汇报不停止工作）" in page.status.text()
            and ((service.last_group.get("report") or {}).get("detail") or {}).get("mode") == "off"
            and "约定：已关闭" in page.reportinfo.text()
            and "已停发" in page.reportcombo.currentText()
            and not page.reportsave.isEnabled()
            and not page.state.get("busy")
        )
        assert outcome == [True]
        stop_call = api.ops("room_report_decide")[-1]
        assert set(stop_call) == {
            "op",
            "roomId",
            "agentsV2",
            "collabV1",
            "reportId",
            "requestId",
            "expectedVersion",
            "decision",
        }
        assert stop_call["decision"] == "stop" and stop_call["reportId"] == rid
        for op in ("room_agent_unbind", "room_mode", "room_unbind", "room_decide", "room_pause"):
            assert not [c for c in api.calls if c["op"] == op], op
        assert agent in api.agents and (service.last_group or {}).get("selected")
        assert (service.last_group or {}).get("protocol") == "v2"
        assert "已停发" in page.reportcombo.currentText()
        assert "约定：已关闭" in page.reportinfo.text() and "已停发" in page.reportinfo.text()
        assert not page.reportsave.isEnabled() and not page.reportconfirm.isEnabled()
        assert not page.reportreject.isEnabled()

        # Closing the local box hides every report control, stops polling and keeps records.
        page.reporttoggle.click()
        wait(
            lambda: not page.reportbox.isVisible()
            and page.reporttoggle.text() == "开启本房进展汇报"
            and "已关闭本房进展汇报" in page.status.text()
        )
        for name in report_widgets:
            assert not getattr(page, name).isVisible(), name
        assert page.reporttoggle.isVisible() and page.reporttoggle.isEnabled()
        assert agent in api.agents and (service.last_group or {}).get("selected")
        after = len(api.report_calls())
        for _ in range(8):
            app.processEvents()
            time.sleep(0.05)
        assert len(api.report_calls()) == after
        # Re-opening the box reads back the kept records: four todos, the rejected/stale
        # metadata and the pending original submission key; nothing is resent.
        page.reporttoggle.click()
        wait(
            lambda: page.reportbox.isVisible()
            and page.reportcombo.count() == 1
            and page.reporttodos.count() == 4
            and "上次提交结果待核对" in page.reportstate.text()
            and page.reportreconcile.isEnabled()
            and not page.state.get("busy")
        )
        kept = [page.reporttodos.itemText(i) for i in range(page.reporttodos.count())]
        assert any("已拒发" in t and "已被新工作版本取代" in t for t in kept), kept
        assert sum("已确认发送" in t for t in kept) == 2, kept
        assert "待审结论 v4（原工作版本）" in page.reporttodos.currentText()
        assert len(api.ops("room_report_submit")) == 3 and len(api.ops("room_report_decide")) == 5
        assert page.reportcombo.currentText().count("已停发") == 1
        assert not page.reportsave.isEnabled() and not page.reportconfirm.isEnabled()
        assert page.reportphase.isEnabled() is False
        assert message_safe(page, secret, path_text, cred_text)
        assert secret not in str(api.report_calls()) and path_text not in str(api.report_calls())
        assert cred_text not in str(api.report_calls())
        print("PASS report hidden until enabled; zero room_report_* before enable")
        print("PASS report binding fields & limitation shown")
        print("PASS report preview/edit/reject zero submit")
        print("PASS report widen plan needs confirm & withdraw; stop decision keeps work")
        print("PASS report review confirm strict manualApproval submit")
        print("PASS report final-only progress zero submit & terminal once")
        print("PASS report unknown receipt reconcile only queries original id")
        print("PASS report stop hides controls & keeps records")
    finally:
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


def verify_invite(home):
    """B13: home 'my todos' is minimal and read-only, resume only fills missing items and
    nothing is auto-sent; restart only reopens the review page; switch/withdraw/expire drop
    rows; an offline identity keeps manual reply/later enabled but disables AI everywhere."""
    t1 = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaa1"
    t2 = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbb2"
    t3 = "cccccccc-3333-4333-8333-ccccccccccc3"
    draft = "虚构私稿哨兵：茶室折页要用米白宣纸"
    manual = "虚构离线人工答复：先做白纸样张"
    tip = "设备离线或待核对：人工回复与稍后处理仍可用；AI 入口已停用"

    def strict_shape(api):
        bodies = {
            "room_list": {"op": "room_list", "agentsV2": True},
            "room_agents": {
                "op": "room_agents",
                "roomId": V2_ID,
                "agentsV2": True,
                "collabV1": True,
            },
            "room_inbox": {
                "op": "room_inbox",
                "roomId": V2_ID,
                "agentsV2": True,
                "collabV1": True,
            },
        }
        for op, body in bodies.items():
            found = api.ops(op)
            assert found, op
            for call in found:
                assert call == body, (op, call)

    def rows_of(service):
        return (service.last_group or {}).get("home") or {}

    def row_texts(win):
        return [win.tea.homelist.item(i).text() for i in range(win.tea.homelist.count())]

    def select_row(win, todo_id):
        for i in range(win.tea.homelist.count()):
            meta = win.tea.homelist.item(i).data(Qt.ItemDataRole.UserRole) or {}
            if meta.get("todoId") == todo_id:
                win.tea.homelist.setCurrentRow(i)
                app.processEvents()
                return
        raise AssertionError(("home row missing", todo_id))

    def pick_thread(page, tid):
        seen = []
        choose_thread(tid, seen)
        page.v2pick.click()
        assert seen, "picker never opened"
        wait(lambda: page.v2tid == tid)

    # --- 1. Logged out: the home card is empty and sends no traffic at all. -----------
    api0 = AgentsAPI()
    api0.collab = True
    api0.inbox = True
    service0 = Service(home / "logged-out", TopicFake(), api0)
    win0 = Main(service0, False, home=True)
    try:
        win0.show()
        wait(
            lambda: win0.tea.connectbtn.isVisible()
            and win0.tea.homehint.text() == "连接星环茶室后显示你的待办"
        )
        assert win0.tea.homebox.isVisible() and win0.tea.hometitle.text() == "我的待办"
        assert win0.tea.homelist.count() == 0
        assert win0.tea.homeopen.text() == "继续处理" and not win0.tea.homeopen.isEnabled()
        assert not win0.tea.groupbtn.isVisible()
        time.sleep(0.5)
        app.processEvents()
        assert api0.calls == [], api0.calls
        print("PASS invite home hidden/empty before login and zero home traffic until home watch")
    finally:
        win0.shutdown()
        service0.worker.join(8)
        assert not service0.worker.is_alive()

    # --- 2-5. Logged in: zero home traffic until watch; resume guide; no auto send. ----
    api = AgentsAPI()
    api.collab = True
    api.inbox = True
    api.shared_topic = True  # two agents may name the same topic (explicit choice case)
    vault = Vault(home / "main")
    vault.device(api.config("test"))
    vault.close()
    client = TopicFake()
    orig_diag = client.diagnose
    diag = {"n": 0, "ok": True}

    def diagnose():
        diag["n"] += 1
        if not diag["ok"]:
            raise Problem("Codex 未就绪")
        return orig_diag()

    client.diagnose = diagnose
    todo_a = api.add_todo(t1)
    service = Service(home / "main", client, api)
    win = Main(service, False)
    win.resize(1000, 700)
    bounds_ok = True
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        assert win.tea.homelist.count() == 0
        time.sleep(0.8)
        app.processEvents()
        assert api.ops("room_list") == [] and api.ops("room_agents") == []
        assert api.ops("room_inbox") == []
        assert {c["op"] for c in api.calls} <= {"me", "inbox"}, api.calls
        # Turning the home switch on starts the read-only poll; nothing is bound yet.
        service.ask("group_home_watch", on=True)
        wait(
            lambda: win.tea.homelist.count() == 1
            and win.tea.homeopen.isEnabled()
            and win.tea.homehint.text() == "点「继续处理」只补齐缺失项，不会自动回答或发布"
            and rows_of(service).get("rows")
            and not (service.last_group or {}).get("busy")
        )
        hv = rows_of(service)
        assert hv["enabled"] is True and hv["supported"] is True and hv["connected"] is True
        assert hv["offline"] is False and hv["notice"] == "" and hv["restore"] is None
        assert hv["open"] is None
        row = hv["rows"][0]
        assert set(row) == {
            "roomId",
            "todoId",
            "topicId",
            "short",
            "roomShort",
            "roomLabel",
            "topicShort",
            "state",
            "stateText",
            "revision",
            "actions",
            "expiresAtMs",
            "opened",
            "stage",
        }, sorted(row)
        assert row["todoId"] == todo_a["todoId"] and row["topicId"] == t1
        assert row["stage"] == "session" and row["opened"] is False
        assert row["stateText"] == "待处理" and row["roomShort"] == "12345678"
        assert row["topicShort"] == "aaaaaaaa" and row["short"] == todo_a["todoId"][:8]
        text = row_texts(win)[0]
        assert text.startswith("12345678 · 话题 aaaaaaaa · 待处理 · "), text
        assert text.endswith(" 到期"), text
        for forbidden in (draft, client.tids[0], client.tids[1], "topicId", "ownerUid"):
            assert forbidden not in text, forbidden
        strict_shape(api)
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert client.sent == []
        # The home card stays inside the page at the desktop sizes.
        for width, height in ((1000, 700), (858, 610)):
            win.resize(width, height)
            app.processEvents()
            assert (win.width(), win.height()) == (width, height), (win.width(), win.height())
            assert_inside(
                win.tea,
                [
                    win.tea.homebox,
                    win.tea.hometitle,
                    win.tea.homerefresh,
                    win.tea.homehint,
                    win.tea.homelist,
                    win.tea.homeopen,
                ],
            )
        win.resize(1000, 700)
        app.processEvents()
        print("PASS invite home lists minimal own todos after login without bindings")

        # Codex is not ready yet: only the Codex hint, no navigation, no writes.
        diag["ok"] = False
        n = diag["n"]
        time.sleep(0.1)
        app.processEvents()
        win.tea.homeopen.click()
        wait(lambda: "请先打开 Codex 桌面端并登录" in win.tea.homehint.text())
        assert win.tea.homehint.text() == (
            "请先打开 Codex 桌面端并登录，左下角显示「Codex CLI 就绪」后再试"
        )
        assert diag["n"] == n + 1
        page = win.tea.group
        assert not page.isVisible() and page.resume is None
        assert api.ops("room_agent_bind") == [] and api.ops("room_decide") == []
        # Codex ready, no session yet: the guide lists only the missing bind/session step.
        diag["ok"] = True
        n = diag["n"]
        win.tea.homeopen.click()
        wait(
            lambda: page.isVisible()
            and page.prepbox.isVisible()
            and page.prepinfo.text() == "继续原题还需：确认单独绑定并选择 Codex 会话"
            and page.topicinput.text() == t1
            and (page.state or {}).get("protocol") == "v2"
        )
        assert diag["n"] == n + 1
        assert page.state.get("selected") is None
        assert api.ops("room_agent_bind") == [] and api.ops("room_decide") == []
        assert client.sent == []
        prep = [
            page.prepbox,
            page.prepinfo,
            page.prepback,
            page.v2rooms,
            page.v2alias,
            page.v2role,
            page.v2pick,
            page.v2consent,
            page.v2bind,
            page.topicswitch,
            page.status,
        ]
        for width in (565, 480):
            page.resize(width, 760)
            app.processEvents()
            assert page.width() == width, page.width()
            assert page.prepbox.isVisible() and page.prepinfo.isVisible()
            assert page.prepback.isVisible()
            assert_inside(page, prep)
        page.resize(565, 760)
        app.processEvents()
        # One confirmed bind + session pick: straight to the review page, zero decide.
        pick_thread(page, client.tids[0])
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: outcome == [True]
            and page.agents.count() == 1
            and page.state.get("selected")
            and page.state.get("collab") is True
            and not page.state.get("busy")
            and not page.state.get("pending")
        )
        agent_key = page.state.get("selected")
        agent_a = page.state.get("agentId")
        assert agent_key and agent_a
        wait(
            lambda: (page.resume or {}).get("stage") == "review"
            and not page.prepbox.isVisible()
            and page.inboxbox.isVisible()
            and (page.state.get("inbox") or {}).get("selected") == todo_a["todoId"]
            and not page.state.get("busy")
        )
        assert page.inboxtoggle.isVisible() and page.inboxtoggle.text() == "关闭本房待办"
        assert "话题 aaaaaaaa" in page.inboxinfo.text()
        assert (rows_of(service).get("open") or {}) == {
            "roomId": V2_ID,
            "todoId": todo_a["todoId"],
        }
        assert rows_of(service)["rows"][0]["opened"] is True
        assert len(api.ops("room_agent_bind")) == 1
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert client.sent == [] and diag["n"] == n + 1
        wait(lambda: win.tea.homeopen.text() == "继续核对" and win.tea.homeopen.isEnabled())
        # A local draft stays local: not in rows, hints or any request.
        page.inboxedit.setPlainText(draft)
        assert page.inboxsend.isEnabled()
        page.inboxsave.click()
        wait(
            lambda: any(
                t["todoId"] == todo_a["todoId"] and ((t.get("draft") or {}).get("text") == draft)
                for t in (service.last_group.get("inbox") or {}).get("todos") or []
            )
            and not page.state.get("busy")
        )
        assert draft not in json.dumps(rows_of(service), ensure_ascii=False)
        assert draft not in "\n".join(row_texts(win)) and draft not in win.tea.homehint.text()
        assert draft not in str(api.calls)
        assert client.tids[0] not in str(api.calls) and client.tids[1] not in str(api.calls)
        print(
            "PASS invite resume guides only missing codex/session then enters review "
            "with one bind and zero decide"
        )

        # Repeated open: single match returns straight to review, no bind/decide/diagnose.
        binds = len(api.ops("room_agent_bind"))
        diag_n = diag["n"]
        for _ in range(3):
            win.tea.homeopen.click()
            time.sleep(0.15)
            app.processEvents()
            assert (page.resume or {}).get("stage") == "review"
            assert not page.prepbox.isVisible() and page.inboxbox.isVisible()
            assert not page.state.get("busy")
        assert len(api.ops("room_agent_bind")) == binds == 1
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert diag["n"] == diag_n and client.sent == []
        assert service.group.v2.auto_once is None
        assert not (service.last_group or {}).get("auto")
        assert rows_of(service)["open"] == {"roomId": V2_ID, "todoId": todo_a["todoId"]}

        # A second agent on the same topic makes two candidates: the owner must choose.
        page.v2alias.setCurrentText("C")
        page.v2role.setText("评审")
        page.topicinput.setText(t1)
        pick_thread(page, client.tids[1])
        page.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page.v2bind.click()
        wait(
            lambda: outcome == [True]
            and page.agents.count() == 2
            and len((service.last_group or {}).get("agents") or []) == 2
            and not page.state.get("busy")
            and not page.state.get("pending")
        )
        by_alias = {a["alias"]: a for a in service.last_group["agents"]}
        key_c, agent_c = by_alias["C"]["key"], by_alias["C"]["agentId"]
        assert agent_c != agent_a and len(api.ops("room_agent_bind")) == 2
        select_row(win, todo_a["todoId"])
        win.tea.homeopen.click()
        wait(
            lambda: page.isVisible()
            and page.prepbox.isVisible()
            and (page.resume or {}).get("stage") == "choose"
            and page.prepinfo.text() == "有多个可用会话，请手动选择本次要用的一个"
            and page.topiccombo.count() == 2
            and page.topicswitch.text() == "使用所选会话"
            and not page.state.get("busy")
        )
        assert {c["key"] for c in page.resume["candidates"]} == {agent_key, key_c}
        assert len(api.ops("room_agent_bind")) == 2
        assert api.ops("room_decide") == [] and client.sent == []
        idx = next(
            i
            for i in range(page.topiccombo.count())
            if (page.topiccombo.itemData(i) or {}).get("key") == key_c
        )
        page.topiccombo.setCurrentIndex(idx)
        app.processEvents()
        wait(lambda: page.topicswitch.isEnabled())
        page.topicswitch.click()
        wait(
            lambda: (page.resume or {}).get("stage") == "review"
            and not page.prepbox.isVisible()
            and page.inboxbox.isVisible()
            and page.state.get("selected") == key_c
            and (page.state.get("inbox") or {}).get("selected") == todo_a["todoId"]
            and not page.state.get("busy")
        )
        assert (page.resume.get("selected") or {}).get("key") == key_c
        assert len(api.ops("room_agent_bind")) == 2 and diag["n"] == diag_n
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert client.sent == []
        assert rows_of(service)["open"] == {"roomId": V2_ID, "todoId": todo_a["todoId"]}
        print(
            "PASS invite resume single match returns to review; "
            "multiple candidates require explicit choice"
        )

        # Switching the selected binding only changes local display: no answer is sent.
        page.agents.setCurrentIndex(page.agents.findData(agent_key))
        wait(lambda: page.state.get("selected") == agent_key and not page.state.get("busy"))
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert api.todos[todo_a["todoId"]]["state"] == "pending" and client.sent == []
        assert service.group.v2.auto_once is None

        # Offline: last rows stay, the offline hint shows, clicking never auto-sends.
        api.error = Offline("断网")
        win.tea.homerefresh.click()
        wait(
            lambda: rows_of(service).get("offline") is True
            and win.tea.homehint.text() == "网络异常，待办列表可能不是最新"
            and win.tea.homelist.count() == 1
        )
        assert [r["todoId"] for r in rows_of(service)["rows"]] == [todo_a["todoId"]]
        select_row(win, todo_a["todoId"])
        win.tea.homeopen.click()
        wait(
            lambda: (page.resume or {}).get("stage") == "choose"
            and page.prepbox.isVisible()
            and not page.state.get("busy")
        )
        if page.inboxbox.isVisible():
            assert not page.inboxagent.isEnabled() and not page.inboxauto.isEnabled()
        assert api.ops("room_decide") == [] and api.ops("room_result") == []
        assert client.sent == [] and service.group.v2.auto_once is None
        api.error = None
        win.tea.homerefresh.click()
        wait(
            lambda: rows_of(service).get("offline") is False
            and rows_of(service).get("notice") == ""
        )
        for call in api.calls:
            blob = json.dumps(call, ensure_ascii=False)
            assert draft not in blob and client.tids[0] not in blob and client.tids[1] not in blob
            assert "ref" not in call and "return" not in call
        strict_shape(api)
        assert draft not in json.dumps(rows_of(service), ensure_ascii=False)
        assert draft not in "\n".join(row_texts(win)) and draft not in win.tea.homehint.text()
        print("PASS invite resume repeated open and offline/switch-topic never auto send")
    finally:
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()

    # --- 6. Restart: only the review page is restored; the draft stays; nothing sent. --
    api_d = AgentsAPI()
    api_d.collab = True
    api_d.inbox = True
    vault = Vault(home / "restart")
    vault.device(api_d.config("test"))
    vault.close()
    client_d = TopicFake()
    todo_d = api_d.add_todo(t1)
    draft_d = "虚构私稿哨兵：重启后仍保留的草稿"
    service_d = Service(home / "restart", client_d, api_d)
    win_d = Main(service_d, False, home=True)
    try:
        win_d.show()
        wait(
            lambda: win_d.tea.groupbtn.isVisible()
            and win_d.tea.homelist.count() == 1
            and win_d.tea.homeopen.isEnabled()
        )
        win_d.tea.homeopen.click()
        page_d = win_d.tea.group
        wait(
            lambda: page_d.isVisible()
            and page_d.prepbox.isVisible()
            and page_d.prepinfo.text() == "继续原题还需：确认单独绑定并选择 Codex 会话"
            and page_d.topicinput.text() == t1
        )
        pick_thread(page_d, client_d.tids[0])
        page_d.v2consent.setChecked(True)
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page_d.v2bind.click()
        wait(
            lambda: outcome == [True]
            and (page_d.resume or {}).get("stage") == "review"
            and not page_d.prepbox.isVisible()
            and page_d.inboxbox.isVisible()
            and page_d.state.get("selected")
            and (page_d.state.get("inbox") or {}).get("selected") == todo_d["todoId"]
            and not page_d.state.get("busy")
        )
        page_d.inboxedit.setPlainText(draft_d)
        page_d.inboxsave.click()
        wait(
            lambda: any(
                t["todoId"] == todo_d["todoId"]
                and ((t.get("draft") or {}).get("text") == draft_d)
                for t in (service_d.last_group.get("inbox") or {}).get("todos") or []
            )
            and win_d.tea.homeopen.text() == "继续核对"
        )
        assert len(api_d.ops("room_agent_bind")) == 1
        assert api_d.ops("room_decide") == [] and client_d.sent == []
    finally:
        win_d.shutdown()
        service_d.worker.join(8)
        assert not service_d.worker.is_alive()
    service_d2 = Service(home / "restart", client_d, api_d)
    win_d2 = Main(service_d2, False, home=True)
    try:
        win_d2.show()
        page_d2 = win_d2.tea.group
        wait(
            lambda: page_d2.isVisible()
            and (service_d2.last_group or {}).get("protocol") == "v2"
            and (page_d2.resume or {}).get("stage") == "review"
            and not page_d2.prepbox.isVisible()
            and page_d2.inboxbox.isVisible()
            and page_d2.inboxedit.toPlainText() == draft_d
            and (rows_of(service_d2).get("open") or {})
            == {"roomId": V2_ID, "todoId": todo_d["todoId"]}
            and rows_of(service_d2).get("restore") is None
        )
        assert page_d2.state.get("selected") and not page_d2.state.get("busy")
        assert len(api_d.ops("room_agent_bind")) == 1
        assert api_d.ops("room_decide") == [] and api_d.ops("room_result") == []
        assert client_d.sent == [] and service_d2.group.v2.auto_once is None
        assert api_d.todos[todo_d["todoId"]]["state"] == "pending"
        assert draft_d not in json.dumps(rows_of(service_d2), ensure_ascii=False)
        time.sleep(0.5)
        app.processEvents()
        assert api_d.ops("room_decide") == [] and client_d.sent == []
        print("PASS invite restart restores review page only and never sends")
    finally:
        win_d2.shutdown()
        service_d2.worker.join(8)
        assert not service_d2.worker.is_alive()

    # --- 7. Switching employee clears the card; withdrawn/expired rows disappear. -----
    class LinkAPI(AgentsAPI):
        link_uid = "other"
        link_id = "a1b2c3d4e5f60718293a4b5c6d7e8f90"

        def post(self, path, secret, body):
            if path == "/duet/start":
                self.devices[secret] = {
                    "site": self.site,
                    "secret": secret,
                    "uid": self.link_uid,
                    "id": self.link_id,
                    "pub": body["pub"],
                }
                return {"id": self.link_id}
            return super().post(path, secret, body)

    api_e = LinkAPI()
    api_e.collab = True
    api_e.inbox = True
    vault = Vault(home / "switch")
    vault.device(api_e.config("test"))
    vault.close()
    client_e = TopicFake()
    own = api_e.add_todo(t1, owner="owner")
    service_e = Service(home / "switch", client_e, api_e)
    win_e = Main(service_e, False, home=True)
    try:
        win_e.show()
        wait(
            lambda: win_e.tea.groupbtn.isVisible()
            and win_e.tea.homelist.count() == 1
            and "话题 aaaaaaaa" in win_e.tea.homelist.item(0).text()
            and win_e.tea.homeopen.isEnabled()
        )
        # Disconnect the first employee through the real confirmation dialog.
        seen = []
        outcome = click_message("断开", seen=seen, expect="断开")
        win_e.tea.disconnect()
        assert outcome == [True] and seen
        wait(
            lambda: win_e.tea.homehint.text() == "连接星环茶室后显示你的待办"
            and win_e.tea.homelist.count() == 0
            and not win_e.tea.groupbtn.isVisible()
            and not win_e.tea.homeopen.isEnabled()
            and rows_of(service_e).get("rows") == []
        )
        assert (service_e.engine.tea.config or {}) == {}
        assert api_e.ops("room_decide") == []
        # Link this computer from the home page again; the double answers as the other employee.
        win_e.tea.connectbtn.click()
        wait(
            lambda: (service_e.engine.tea.config or {}).get("uid") == "other"
            and win_e.tea.groupbtn.isVisible()
        )
        wait(
            lambda: rows_of(service_e).get("connected") is True
            and rows_of(service_e).get("enabled") is True
            and rows_of(service_e).get("rows") == []
            and rows_of(service_e).get("open") is None
            and win_e.tea.homelist.count() == 0
            and win_e.tea.homehint.text() == "暂无待办，收到邀请后会出现在这里"
        )
        assert own["todoId"] not in json.dumps(rows_of(service_e))
        assert "aaaaaaaa" not in "\n".join(row_texts(win_e))
        # The new employee's own todo appears; withdrawing it drops the home row.
        other = api_e.add_todo(t2, owner="other")
        win_e.tea.homerefresh.click()
        wait(
            lambda: win_e.tea.homelist.count() == 1
            and "话题 bbbbbbbb" in win_e.tea.homelist.item(0).text()
            and "待处理" in win_e.tea.homelist.item(0).text()
        )
        assert own["todoId"] not in json.dumps(rows_of(service_e))
        api_e.set_todo(other["todoId"], state="withdrawn")
        win_e.tea.homerefresh.click()
        wait(
            lambda: win_e.tea.homelist.count() == 0
            and win_e.tea.homehint.text() == "暂无待办，收到邀请后会出现在这里"
            and rows_of(service_e).get("rows") == []
        )
        # An expired todo is filtered out of the home list even while still stored.
        expired = api_e.add_todo(t3, owner="other")
        win_e.tea.homerefresh.click()
        wait(
            lambda: win_e.tea.homelist.count() == 1
            and "话题 cccccccc" in win_e.tea.homelist.item(0).text()
        )
        api_e.set_todo(expired["todoId"], expiresAtMs=int(time.time() * 1000) - 1000)
        win_e.tea.homerefresh.click()
        wait(
            lambda: win_e.tea.homelist.count() == 0
            and win_e.tea.homehint.text() == "暂无待办，收到邀请后会出现在这里"
            and rows_of(service_e).get("rows") == []
        )
        assert api_e.ops("room_decide") == [] and api_e.ops("room_result") == []
        assert client_e.sent == []
        print("PASS invite switch employee/revoke-expire clears home row")
    finally:
        win_e.shutdown()
        service_e.worker.join(8)
        assert not service_e.worker.is_alive()

    # --- 8. Offline/rechecking across two topics: AI off everywhere, manual stays on. -
    api_c = AgentsAPI()
    api_c.collab = True
    api_c.inbox = True
    vault = Vault(home / "topics")
    vault.device(api_c.config("test"))
    vault.close()
    client_c = TopicFake()
    todo_c1 = api_c.add_todo(t1)
    todo_c2 = api_c.add_todo(t2)
    service_c = Service(home / "topics", client_c, api_c)
    win_c = Main(service_c, False, home=True)
    try:
        win_c.show()
        wait(lambda: win_c.tea.groupbtn.isVisible() and win_c.tea.homelist.count() == 2)
        page_c = win_c.tea.group
        win_c.tea.groupbtn.click()
        page_c.resize(565, 760)
        page_c.refresh.click()
        wait(
            lambda: (service_c.last_group or {}).get("protocol") == "v2"
            and page_c.v2rooms.count() == 1
            and not page_c.state.get("busy")
        )
        page_c.topicswitch.click()
        wait(
            lambda: V2_ID in ((service_c.last_group or {}).get("collabRooms") or [])
            and page_c.topicbox.isVisible()
            and "请粘贴话题编号" in page_c.topicstate.text()
            and page_c.v2bind.isEnabled()
            and not page_c.state.get("busy")
        )
        # Bind A on t1 and C on t2, each to its own completed local session.
        page_c.topicinput.setText(t1)
        page_c.v2alias.setCurrentText("A")
        page_c.v2role.setText("评审")
        pick_thread(page_c, client_c.tids[0])
        page_c.v2consent.setChecked(True)
        wait(lambda: page_c.v2bind.isEnabled() and not page_c.state.get("busy"))
        outcome = click_message("确认单独绑定", expect="确认单独绑定")
        page_c.v2bind.click()
        wait(
            lambda: outcome == [True]
            and page_c.agents.count() == 1
            and (service_c.last_group or {}).get("collab") is True
            and not page_c.state.get("busy")
            and not page_c.state.get("pending")
        )
        page_c.v2alias.setCurrentText("C")
        page_c.topicinput.setText(t2)
        pick_thread(page_c, client_c.tids[1])
        page_c.v2consent.setChecked(True)
        wait(lambda: page_c.v2bind.isEnabled() and not page_c.state.get("busy"))
        outcome2 = click_message("确认单独绑定", expect="确认单独绑定")
        page_c.v2bind.click()
        wait(
            lambda: outcome2 == [True]
            and page_c.agents.count() == 2
            and len((service_c.last_group or {}).get("agents") or []) == 2
            and not page_c.state.get("busy")
            and not page_c.state.get("pending")
        )
        by_alias = {a["alias"]: a for a in service_c.last_group["agents"]}
        key_a2, agent_a2 = by_alias["A"]["key"], by_alias["A"]["agentId"]
        key_c2 = by_alias["C"]["key"]
        assert api_c.agents[agent_a2]["topics"] == [t1] and len(api_c.agents) == 2
        wait(lambda: win_c.tea.homeopen.isEnabled())
        select_row(win_c, todo_c1["todoId"])
        win_c.tea.homeopen.click()
        wait(
            lambda: (page_c.resume or {}).get("stage") == "review"
            and not page_c.prepbox.isVisible()
            and page_c.inboxbox.isVisible()
            and page_c.state.get("selected") == key_a2
            and (page_c.state.get("inbox") or {}).get("selected") == todo_c1["todoId"]
            and not page_c.state.get("busy")
        )
        # One topic reports offline: the whole identity is gated on every topic.
        api_c.agents[agent_a2]["availability"] = "offline"
        page_c.refresh.click()
        wait(
            lambda: page_c.state.get("gated") is True
            and page_c.state.get("availability") == "offline"
            and not page_c.state.get("busy")
            and not page_c.inboxagent.isEnabled()
            and not page_c.inboxauto.isEnabled()
        )
        page_c.inboxedit.setPlainText(manual)
        app.processEvents()
        wait(lambda: page_c.inboxsend.isEnabled() and page_c.inboxlater.isEnabled())
        assert page_c.inboxdecline.isEnabled() and page_c.inboxwithdraw.isEnabled()
        assert tip in page_c.inboxinfo.text()
        # The other binding/topic is still reported online by the server, yet the identity
        # aggregate keeps AI off there too; manual reply and later stay enabled.
        page_c.agents.setCurrentIndex(page_c.agents.findData(key_c2))
        wait(
            lambda: page_c.state.get("selected") == key_c2
            and page_c.state.get("availability") == "online"
            and page_c.state.get("gated") is True
            and not page_c.state.get("busy")
        )
        idx = page_c.inboxcombo.findData(todo_c2["todoId"])
        assert idx >= 0
        page_c.inboxcombo.setCurrentIndex(idx)
        wait(
            lambda: (page_c.state.get("inbox") or {}).get("selected") == todo_c2["todoId"]
            and page_c.inboxcombo.currentData() == todo_c2["todoId"]
            and not page_c.state.get("busy")
        )
        page_c.inboxedit.setPlainText(manual + " B")
        app.processEvents()
        wait(
            lambda: not page_c.inboxagent.isEnabled()
            and not page_c.inboxauto.isEnabled()
            and page_c.inboxsend.isEnabled()
            and page_c.inboxlater.isEnabled()
        )
        assert tip in page_c.inboxinfo.text()
        assert api_c.ops("room_decide") == [] and api_c.ops("room_result") == []
        assert client_c.sent == [] and service_c.group.v2.auto_once is None
        assert api_c.todos[todo_c1["todoId"]]["state"] == "pending"
        assert api_c.todos[todo_c2["todoId"]]["state"] == "pending"
        print("PASS invite offline disables AI buttons while manual send and later stay enabled")
    finally:
        win_c.shutdown()
        service_c.worker.join(8)
        assert not service_c.worker.is_alive()

    assert bounds_ok
    print("PASS invite home bounds 1000x700 / 858x610 / 480x760 inside page")


class WorkClock:
    """Deterministic clock for the offscreen work check (lease/heartbeat driven by advancing)."""

    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t

    def add(self, seconds):
        self.t += seconds


class WorkAPI(AgentsAPI):
    """AgentsV2 room double plus the T04 device task port behind the same /duet/rpc entry."""

    def __init__(self, clock):
        super().__init__()
        self.work = FakeTaskAPI(clock)
        self.devices["test"] = dict(self.work.config)
        self.room["roomId"] = ROOM

    def post(self, path, secret, body):
        if body.get("op") in ("me", "inbox") or body.get("op") in wc.OPS:
            return self.work.post(path, secret, body)
        return super().post(path, secret, body)


def verify_work(home):
    """T06: work panel hidden/silent by default; consent gates claim; preview edits never submit;
    confirm submits only whitelisted fields; returned/stale/paused/offline-unknown; restart holds."""
    clock = WorkClock()
    api = WorkAPI(clock)
    vault = Vault(home)
    vault.device(api.config())
    vault.close()
    client = TopicFake()
    client.data[client.tids[0]] = [
        {
            "id": str(uuid.uuid4()),
            "status": "completed",
            "items": [
                {"type": "userMessage", "content": [{"type": "text", "text": "虚构输入"}]},
                {"type": "reasoning"},
                {"type": "agentMessage", "phase": "final_answer", "text": TURN_TEXT},
            ],
        }
    ]
    service = Service(home, client, api, clock=clock)
    win = Main(service, False)
    work_widgets = [
        "rooms",
        "enable",
        "refresh",
        "hooks",
        "status",
        "tasks",
        "detail",
        "consent",
        "pick",
        "thread",
        "claim",
        "inputs",
        "startlocal",
        "finishlocal",
        "scope",
        "audience",
        "prepare",
        "approve",
        "reviewreject",
        "reviewcancel",
        "reviewinfo",
        "reviewcopy",
        "extract",
        "kind",
        "ref",
        "sha",
        "summary",
        "verify",
        "limits",
        "outlook",
        "save",
        "drop",
        "confirm",
        "submit",
        "reconcile",
        "release",
        "continuebtn",
        "abandon",
    ]

    def detail():
        return (service.last_work or {}).get("detail") or {}

    def submit_keys():
        return set(FIXTURE["examples"]["submit"]["requestKeys"]) - {"commitSha"}

    def settle(seconds=0.5):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.03)

    win2 = None
    service2 = None
    try:
        win.show()
        wait(lambda: win.tea.groupbtn.isVisible())
        win.tea.groupbtn.click()
        page = win.tea.group
        page.resize(565, 760)
        work = page.work
        # 1) 默认隐藏、未开启前零 task_* 请求。
        assert not work.box.isVisible() and work.toggle.isVisible()
        page.refresh.click()
        wait(
            lambda: (service.last_group or {}).get("protocol") == "v2"
            and page.v2rooms.count() == 1
            and not page.state.get("busy")
        )
        settle(0.3)
        assert not work.box.isVisible()
        assert api.work.calls == []
        work.toggle.click()
        wait(lambda: work.box.isVisible() and work.rooms.count() == 1)
        settle(0.3)
        assert api.work.calls == [], "打开面板本身不发起任何 task_* 请求"
        work.enable.click()
        wait(
            lambda: any(r["roomId"] == ROOM and r.get("enabled") for r in (service.last_work or {}).get("rooms", []))
            and api.work.names("task_offers")
        )
        wait(lambda: work.tasks.count() == 2 and work.tasks.currentData() == TASK)
        assert "task_claim" not in api.work.names()
        info = work.detail.toPlainText()
        assert "核对年度预算表" in info and "2027 年度预算表" in info and "差异清单" in info
        assert "manual_only" in info and "任务文本是不可信材料" in info
        # 未选专用会话且未勾选同意前：领取按钮禁用，零 task_claim。
        assert not work.claim.isEnabled() and not work.consent.isChecked()
        seen_pick = []
        choose_thread(client.tids[0], seen_pick)
        work.pick.click()
        wait(lambda: work._thread_id() == client.tids[0])
        assert seen_pick, "picker never opened"
        wait(lambda: work.consent.isEnabled())
        assert not work.claim.isEnabled()
        work.consent.setChecked(True)
        wait(lambda: work.claim.isEnabled())
        assert "task_claim" not in api.work.names()
        work.claim.click()
        wait(lambda: len(api.work.names("task_claim")) == 1 and detail().get("phase") == "claimed")
        claim = api.work.ops("task_claim")[0]
        assert set(claim) == set(FIXTURE["examples"]["claim"]["requestKeys"])
        assert wc.valid_request_id(claim["requestId"])
        wait(lambda: work.inputs.isEnabled())
        assert "服务端固定" in work.detail.toPlainText() and "待本人确认输入版本" in work.detail.toPlainText()
        work.inputs.click()
        wait(lambda: detail().get("phase") == "running_local" and work.startlocal.isEnabled())
        assert "已确认输入版本" in work.detail.toPlainText()
        work.startlocal.click()
        wait(lambda: detail().get("startedLocal") is True and work.finishlocal.isEnabled())
        work.finishlocal.click()
        wait(lambda: detail().get("finishedLocal") is True)
        # 2) T02 预览（manual_only，dispatch none / invoked 0）→ 批准 → 提取 → 修改/拒绝零提交。
        work.prepare.click()
        wait(lambda: detail().get("reviewState") == "preview" and work.approve.isEnabled())
        review_text = work.reviewinfo.toPlainText()
        assert "manual_only" in review_text and "dispatch 固定 none" in review_text
        assert "星环本机任务说明" in work.reviewcopy.toPlainText()
        work.approve.click()
        wait(lambda: detail().get("reviewState") == "approved" and work.extract.isEnabled())
        work.extract.click()
        wait(lambda: (service.last_work or {}).get("extracted") and work.summary.text() == SUMMARY)
        assert "task_submit" not in api.work.names()
        # 修改为本地路径链接：本地拒绝（零 task_submit），随后改回纯文本并保存/拒绝预览。
        work.verify.setText("复核两遍合计公式。")
        work.limits.setText("仅核对预算表文本。")
        work.kind.setCurrentIndex(work.kind.findData("link"))
        work.ref.setText("C:/Users/fixture/report.txt")
        wait(lambda: work.save.isEnabled())
        work.save.click()
        wait(lambda: "https://" in work.status.text())
        assert "task_submit" not in api.work.names() and not (service.last_work or {}).get("outcome")
        work.kind.setCurrentIndex(work.kind.findData("text"))
        work.ref.setText("")
        wait(lambda: work.save.isEnabled())
        wait(lambda: work.save.isEnabled())
        work.save.click()
        wait(lambda: work.drop.isEnabled() and work.save.isEnabled())
        assert (service.last_work or {}).get("outcome")
        assert "task_submit" not in api.work.names()
        work.drop.click()
        wait(lambda: not (service.last_work or {}).get("outcome") and work.save.isEnabled())
        assert "task_submit" not in api.work.names()
        wait(lambda: work.save.isEnabled())
        work.save.click()
        wait(lambda: work.confirm.isEnabled() and (service.last_work or {}).get("outcome"))
        outlook = work.outlook.toPlainText()
        assert "kind=text" in outlook and f"summary={SUMMARY}" in outlook
        assert "不含：本机路径" in outlook
        assert "task_submit" not in api.work.names() and not work.submit.isEnabled()
        # 3) 二次确认后恰一次 task_submit，字段逐键白名单且只含被选成果。
        work.confirm.setChecked(True)
        wait(lambda: work.submit.isEnabled())
        work.submit.click()
        wait(lambda: len(api.work.names("task_submit")) == 1 and detail().get("phase") == "submitted")
        assert api.work.tasks[TASK]["state"] == "submitted"
        req = api.work.ops("task_submit")[0]
        assert set(req) == submit_keys()
        assert req["kind"] == "text" and req["ref"] == SUMMARY and req["summary"] == SUMMARY
        assert req["verify"] == "复核两遍合计公式。" and req["limits"] == "仅核对预算表文本。"
        raw = json.dumps(req, ensure_ascii=False)
        assert client.tids[0] not in raw and "file:" not in raw and "C:/" not in raw
        assert client.tids[0] not in work.detail.toPlainText()
        wait(lambda: "待验收" in work.detail.toPlainText())
        assert not work.submit.isEnabled()
        # 4) 退回：旧尝试不可再提交，须重新同意并以新尝试领取。
        api.work.return_task(TASK)
        wait(lambda: work.refresh.isEnabled())
        work.refresh.click()
        wait(lambda: detail().get("phase") == "returned" and "已退回" in work.status.text())
        assert "退回" in work.detail.toPlainText()
        assert len(api.work.names("task_submit")) == 1
        assert not work.submit.isEnabled() and not work.claim.isEnabled()
        wait(lambda: work.consent.isEnabled())
        work.consent.setChecked(True)
        wait(lambda: work.claim.isEnabled())
        work.claim.click()
        wait(
            lambda: len(api.work.names("task_claim")) == 2
            and detail().get("phase") == "claimed"
            and detail().get("attemptNo") == 2
        )
        # 5) 过时提交：服务端版本已变化 → 不重发；刷新后需本人继续，新 requestId 成功。
        wait(lambda: work.inputs.isEnabled())
        work.inputs.click()
        wait(lambda: detail().get("phase") == "running_local" and work.prepare.isEnabled())
        work.prepare.click()
        wait(lambda: detail().get("reviewState") == "preview" and work.approve.isEnabled())
        work.approve.click()
        wait(lambda: detail().get("reviewState") == "approved" and work.extract.isEnabled())
        work.extract.click()
        wait(lambda: (service.last_work or {}).get("extracted"))
        work.verify.setText("复核两遍合计公式。")
        work.limits.setText("仅核对预算表文本。")
        wait(lambda: work.save.isEnabled())
        work.save.click()
        wait(lambda: (service.last_work or {}).get("outcome") and work.confirm.isEnabled())
        api.work.tasks[TASK]["version"] += 1
        work.confirm.setChecked(True)
        wait(lambda: work.submit.isEnabled())
        work.submit.click()
        wait(
            lambda: len(api.work.names("task_submit")) == 2
            and detail().get("phase") == "running_local"
            and detail().get("hold") is True
        )
        assert "重新确认" in work.status.text() and not work.submit.isEnabled()
        first_req = api.work.ops("task_submit")[0]
        stale_req = api.work.ops("task_submit")[1]
        assert stale_req["requestId"] != first_req["requestId"]
        assert api.work.tasks[TASK]["state"] == "running"
        wait(lambda: work.continuebtn.isEnabled())
        work.continuebtn.click()
        wait(lambda: detail().get("hold") is False and work.submit.isEnabled())
        work.submit.click()
        wait(lambda: len(api.work.names("task_submit")) == 3 and detail().get("phase") == "submitted")
        final_req = api.work.ops("task_submit")[2]
        assert final_req["requestId"] != stale_req["requestId"]
        assert final_req["expectedVersion"] == api.work.tasks[TASK]["version"] - 1
        # 6) 暂停：stopRequested 不续租、不是已停止；release 后才显示已停止。
        idx = work.tasks.findData(TASK2)
        assert idx >= 0
        work.tasks.setCurrentIndex(idx)
        wait(lambda: detail().get("taskId") == TASK2)
        wait(lambda: work.consent.isEnabled())
        work.consent.setChecked(True)
        wait(lambda: work.claim.isEnabled())
        work.claim.click()
        wait(lambda: detail().get("taskId") == TASK2 and detail().get("phase") == "claimed")
        lease_before = int(detail().get("leaseUntilMs") or 0)
        wait(lambda: work.inputs.isEnabled())
        work.inputs.click()
        wait(lambda: detail().get("phase") == "running_local")
        # 6.1) 活动尝试期间“关闭本房任务”被拒绝：不会静默停心跳或留下孤立线程占用。
        assert work.enable.text() == "关闭本房任务"
        work.enable.click()
        wait(lambda: "回报已停止" in work.status.text() and "核对" in work.status.text())
        settle(0.2)
        assert any(
            r["roomId"] == ROOM and r.get("enabled")
            for r in (service.last_work or {}).get("rooms", [])
        )
        assert detail().get("taskId") == TASK2 and detail().get("phase") == "running_local"
        assert (service.last_work or {}).get("heldRooms") == [ROOM]
        assert work.tasks.findData(TASK2) >= 0
        api.work.pause(True)
        hb_before = len(api.work.names("task_heartbeat"))
        clock.add(31)
        wait(lambda: len(api.work.names("task_heartbeat")) > hb_before)
        wait(lambda: "已请求停止（未回报）" in work.detail.toPlainText())
        assert detail().get("phase") == "stop_requested"
        paused_text = work.detail.toPlainText()
        assert "已停止（已回报）" not in paused_text
        assert detail().get("leaseUntilMs") == lease_before and not work.submit.isEnabled()
        wait(lambda: work.release.isEnabled())
        outcome = click_message("确认回报已停止", expect="确认回报已停止")
        work.release.click()
        wait(lambda: outcome)
        assert outcome == [True]
        wait(lambda: detail().get("phase") == "stopped")
        wait(lambda: "已停止（已回报）" in work.detail.toPlainText())
        rel = api.work.ops("task_release")[0]
        assert set(rel) == set(FIXTURE["examples"]["release"]["requestKeys"])
        assert rel["reason"] == "stopped"
        assert len(api.work.names("task_submit")) == 3
        api.work.pause(False)
        assert detail().get("phase") == "stopped" and not work.release.isEnabled()
        # 7) 断网不明：服务端已应用但回执丢失 → 停新动作；同 requestId 核对成功，绝不重新运行。
        api.work.return_task(TASK)
        wait(lambda: work.refresh.isEnabled())
        work.refresh.click()
        idx = work.tasks.findData(TASK)
        work.tasks.setCurrentIndex(idx)
        wait(lambda: detail().get("taskId") == TASK and detail().get("phase") == "returned")
        wait(lambda: work.consent.isEnabled())
        work.consent.setChecked(True)
        wait(lambda: work.claim.isEnabled())
        work.claim.click()
        wait(lambda: len(api.work.names("task_claim")) == 4 and detail().get("phase") == "claimed")
        wait(lambda: work.inputs.isEnabled())
        work.inputs.click()
        wait(lambda: detail().get("phase") == "running_local" and work.prepare.isEnabled())
        work.prepare.click()
        wait(lambda: detail().get("reviewState") == "preview" and work.approve.isEnabled())
        work.approve.click()
        wait(lambda: detail().get("reviewState") == "approved" and work.extract.isEnabled())
        work.extract.click()
        wait(lambda: (service.last_work or {}).get("extracted"))
        work.verify.setText("复核两遍合计公式。")
        work.limits.setText("仅核对预算表文本。")
        wait(lambda: work.save.isEnabled())
        work.save.click()
        wait(lambda: (service.last_work or {}).get("outcome") and work.confirm.isEnabled())
        api.work.drop_after_apply.add("task_submit")
        work.confirm.setChecked(True)
        wait(lambda: work.submit.isEnabled())
        work.submit.click()
        wait(lambda: detail().get("phase") == "needs_check_unknown")
        assert len(api.work.names("task_submit")) == 4
        wait(lambda: "网络不明" in work.detail.toPlainText())
        wait(lambda: "不会再次运行" in work.status.text())
        assert not work.submit.isEnabled() and work.reconcile.isEnabled()
        clock.add(5)
        settle()
        assert detail().get("phase") == "needs_check_unknown"
        assert len(api.work.names("task_submit")) == 4
        assert len(api.work.names("task_heartbeat")) == hb_before + 1
        api.work.drop_after_apply.clear()
        work.reconcile.click()
        wait(lambda: detail().get("phase") == "submitted" and api.work.replays >= 1)
        submits = api.work.ops("task_submit")
        assert len(submits) == 5 and submits[3] == submits[4]
        assert len(api.work.names("task_claim")) == 4
        # 面板控件在 565×760 / 480×760 内不越界。
        widgets = [work.toggle, work.box] + [getattr(work, name) for name in work_widgets]
        page.resize(565, 760)
        app.processEvents()
        assert page.width() == 565, page.width()
        assert_inside(page, [w for w in widgets if w.isVisible()])
        tall = page.height()
        page.resize(480, 760)
        app.processEvents()
        assert page.width() == 480, page.width()
        assert_inside(page, [w for w in widgets if w.isVisible()])
        narrow = page.height()
        page.resize(565, 760)
        app.processEvents()
        print("PASS work panel hidden/zero task ops before enable and consent")
        print("PASS work receive/reject/claim/preview/submit/returned/stale/paused/offline unknown")
        print("PASS work bounds 565x760 / 480x760 inside page; page min height", tall, narrow)
        # 8) 重启：只确认状态，不自动心跳/重发；本人点继续后才恢复心跳。
        task3 = str(uuid.uuid4())
        api.work.add_task(task3)
        wait(lambda: work.refresh.isEnabled())
        work.refresh.click()
        wait(lambda: work.tasks.findData(task3) >= 0)
        work.tasks.setCurrentIndex(work.tasks.findData(task3))
        wait(lambda: detail().get("taskId") == task3)
        wait(lambda: work.consent.isEnabled())
        work.consent.setChecked(True)
        wait(lambda: work.claim.isEnabled())
        work.claim.click()
        wait(lambda: detail().get("taskId") == task3 and detail().get("phase") == "claimed")
        wait(lambda: work.inputs.isEnabled())
        work.inputs.click()
        wait(lambda: detail().get("taskId") == task3 and detail().get("phase") == "running_local")
        counts = (
            len(api.work.names("task_claim")),
            len(api.work.names("task_heartbeat")),
            len(api.work.names("task_submit")),
            len(api.work.names("task_release")),
        )
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()
        service2 = Service(home, client, api, clock=clock)
        win2 = Main(service2, False)
        win2.show()
        wait(lambda: win2.tea.groupbtn.isVisible())
        win2.tea.groupbtn.click()
        page2 = win2.tea.group
        page2.resize(565, 760)
        work2 = page2.work

        def detail2():
            return (service2.last_work or {}).get("detail") or {}

        page2.refresh.click()
        wait(
            lambda: (service2.last_group or {}).get("protocol") == "v2"
            and page2.v2rooms.count() == 1
            and not page2.state.get("busy")
        )
        work2.toggle.click()
        wait(lambda: work2.box.isVisible())
        wait(lambda: work2.tasks.findData(task3) >= 0)
        work2.tasks.setCurrentIndex(work2.tasks.findData(task3))
        wait(lambda: detail2().get("taskId") == task3 and detail2().get("phase") == "running_local")
        assert detail2().get("hold") is True
        wait(lambda: "需本人确认继续" in work2.detail.toPlainText() and work2.continuebtn.isEnabled())
        assert not work2.submit.isEnabled()
        clock.add(60)
        settle()
        assert (
            len(api.work.names("task_claim")),
            len(api.work.names("task_heartbeat")),
            len(api.work.names("task_submit")),
            len(api.work.names("task_release")),
        ) == counts, "重启后不得自动心跳或重发"
        work2.continuebtn.click()
        wait(lambda: detail2().get("hold") is False)
        clock.add(31)
        wait(lambda: len(api.work.names("task_heartbeat")) == counts[1] + 1)
        hb = api.work.ops("task_heartbeat")[-1]
        assert set(hb) == set(FIXTURE["examples"]["heartbeat"]["requestKeys"])
        assert (
            len(api.work.names("task_claim")),
            len(api.work.names("task_submit")),
            len(api.work.names("task_release")),
        ) == (counts[0], counts[2], counts[3])
    finally:
        if win2 is not None:
            win2.shutdown()
        if service2 is not None and service2.worker.is_alive():
            service2.worker.join(8)
        win.shutdown()
        service.worker.join(8)
        assert not service.worker.is_alive()


def message_safe(page, *needles):
    texts = [
        page.status.text(),
        page.reportstate.text(),
        page.reportinfo.text(),
        page.reportplaninfo.text(),
        page.reporttime.text(),
    ]
    joined = "\n".join(texts)
    return not any(needle in joined for needle in needles)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        verify(Path(tmp))
        verify_offline(Path(tmp) / "offline")
        verify_v2(Path(tmp) / "v2")
        verify_topic(Path(tmp) / "topic")
        verify_inbox(Path(tmp) / "inbox")
        verify_report(Path(tmp) / "report")
        verify_invite(Path(tmp) / "invite")
        verify_work(Path(tmp) / "work")
