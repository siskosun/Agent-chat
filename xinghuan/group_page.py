"""Modeless controls for the active public discussion."""

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QLineEdit, QPlainTextEdit, QWidget

from .common import Problem
from .compose import Picker, confirm
from .group_turn import role_text
from .visual import GRAY, INK, RUST, box, btn, label, row


def _until(ms):
    return time.strftime("%m-%d %H:%M", time.localtime(ms / 1000))


def _flags(a):
    flags = []
    if a.get("pending"):
        flags.append("待确认绑定")
    if a.get("stop"):
        flags.append("本机已停止")
    if a.get("halted"):
        flags.append("已停用")
    if a.get("legacy"):
        flags.append("一期兼容位")
    elif a.get("boundHere"):
        flags.append("本机已绑定")
    else:
        flags.append("其他设备或未绑定")
    flags.append("房间暂停" if a.get("roomState") == "paused" else "房间进行中")
    return " · ".join(flags)


def _agent_line(a):
    return f"{a['label']} · {a['alias']} · {a['roleText'] or '未填职责'} · {_until(a['expiresAtMs'])} 到期 · {_flags(a)}"


class GroupPage(QDialog):
    def __init__(self, parent, service):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("飞书群讨论 · 星环茶室")
        self.resize(565, 610)
        layout = box(self, pad=22, gap=12)
        layout.addWidget(label("飞书群讨论", 22, INK, 700))
        layout.addWidget(
            label(
                "群内全员可读，服务器可处理正文。提示无法保证本地工具隔离，请仅绑定低权限专用会话。关闭面板后仍会继续轮询，停止请解绑。",
                14,
                RUST,
                500,
                True,
            )
        )
        line = row()
        self.rooms = QComboBox()
        self.rooms.setMinimumHeight(36)
        self.agents = QComboBox()
        self.agents.setMinimumHeight(36)
        self.agents.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.agents.setMinimumContentsLength(8)
        self.refresh = btn("刷新房间", lambda: self.ask("refresh"), "link")
        line.addWidget(self.rooms, 1)
        line.addWidget(self.agents, 1)
        line.addWidget(self.refresh)
        layout.addLayout(line)
        self.bindinginfo = label("", 13, GRAY, 500, True)
        layout.addWidget(self.bindinginfo)
        self.modebar = QWidget()
        mode_line = row(self.modebar)
        self.modeinfo = label("", 14, GRAY, 500, True)
        self.modebtn = btn("切换为自动讨论", self.toggle_mode)
        mode_line.addWidget(self.modeinfo, 1)
        mode_line.addWidget(self.modebtn)
        layout.addWidget(self.modebar)
        # V1 new-binding form (unchanged).
        self.pick = btn("选择专用 Codex 会话", self.choose)
        self.consent = QCheckBox("我确认使用低权限专用会话，允许在此群公开回复")
        self.auto = QCheckBox("仅本房本次自动讨论，跳过入队确认和回群预览")
        self.bind = btn("绑定房间", self.bind_room, "primary")
        # V2 new-binding form: room + alias, role, dedicated thread, separate consent, auto.
        self.v2form = QWidget()
        v2line = row(self.v2form)
        self.v2rooms = QComboBox()
        self.v2rooms.setMinimumHeight(36)
        self.v2rooms.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.v2rooms.setMinimumContentsLength(8)
        self.v2alias = QComboBox()
        self.v2alias.setMinimumHeight(36)
        self.v2alias.setMinimumContentsLength(2)
        self.v2alias.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        v2line.addWidget(self.v2rooms, 3)
        v2line.addWidget(self.v2alias, 1)
        layout.addWidget(self.v2form)
        self.v2role = QLineEdit()
        self.v2role.setPlaceholderText("职责说明（可空，≤240 字，仅作讨论背景，不代表权限）")
        self.v2role.setMaxLength(240)
        self.v2role.setMinimumHeight(38)
        layout.addWidget(self.v2role)
        self.v2pick = btn("选择专用 Codex 会话", self.choose_v2)
        self.v2consent = QCheckBox("我确认使用低权限专用会话，允许在此群公开回复")
        self.v2auto = QCheckBox("仅本房本次自动讨论，跳过入队确认和回群预览")
        self.v2bind = btn("绑定 Agent", self.bind_agent, "primary")
        self.status = label("", 14, GRAY, 500, True)
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setPlaceholderText("公开问题和讨论记录")
        self.editor = QPlainTextEdit()
        self.editor.setPlaceholderText("回群前可编辑答复")
        for widget in (
            self.pick,
            self.consent,
            self.auto,
            self.bind,
            self.v2role,
            self.v2pick,
            self.v2consent,
            self.v2auto,
            self.v2bind,
            self.status,
            self.events,
            self.editor,
        ):
            layout.addWidget(widget)
        actions = row()
        self.unbind = btn("解绑", lambda: self.unbind_binding())
        self.cancel = btn("取消答复", self.decline_job)
        self.accept = btn("确认入队", self.accept_job, "primary")
        actions.addWidget(self.unbind)
        actions.addStretch()
        actions.addWidget(self.cancel)
        actions.addWidget(self.accept)
        layout.addLayout(actions)
        self.rooms.currentIndexChanged.connect(self.clear_choice)
        self.agents.currentIndexChanged.connect(self.pick_agent)
        self.v2rooms.currentIndexChanged.connect(self.v2_room_changed)
        self.previous = None
        self.v2previous = None
        self.v2rooms_sig = None
        self.v2agents_sig = None
        self.v2tid = None
        self.filling = False
        self.clear_choice()
        self.render(service.last_group or {})
        service.group_changed.connect(self.render)

    def clear_choice(self):
        self.tid = None
        self.pick.setText("选择专用 Codex 会话")
        self.consent.setChecked(False)
        self.auto.setChecked(False)

    def choose(self):
        picker = Picker(self, self.service, (self.rooms.currentData() or {}).get("slot", ""))
        if picker.exec() == QDialog.Accepted:
            self.tid = picker.result_row["id"]
            self.pick.setText(picker.result_row["title"][:40])
            self.consent.setChecked(False)
        picker.deleteLater()

    def choose_v2(self):
        side = self.v2alias.currentText() or "A"
        picker = Picker(self, self.service, side)
        if picker.exec() == QDialog.Accepted:
            self.v2tid = picker.result_row["id"]
            self.v2pick.setText(picker.result_row["title"][:40])
            self.v2consent.setChecked(False)
        picker.deleteLater()

    def ask(self, op, **fields):
        def done(_, error):
            if error:
                self.status.setText(error)

        self.service.ask("group_" + op, done, **fields)

    def bind_room(self):
        if not self.tid or not self.consent.isChecked():
            self.status.setText("请选择专用会话并确认授权")
            return
        self.ask(
            "bind", tid=self.tid, room=self.rooms.currentData(), consent=True, auto=self.auto.isChecked()
        )

    def bind_agent(self):
        room = self.v2rooms.currentData()
        alias = self.v2alias.currentText()
        try:
            role = role_text(self.v2role.text())
        except Problem as exc:
            self.status.setText(str(exc))
            return
        if not room or not alias or not self.v2tid or not self.v2consent.isChecked():
            self.status.setText("请选择房间、别名、专用会话并确认授权")
            return
        if not confirm(
            self,
            "新绑定单独确认",
            f"将在房间 {room['label']} 以别名 {alias} 新增一条独立绑定。\n\n"
            f"职责：{role or '未填写'}（只作讨论背景，不代表任何权限）\n"
            f"专用会话：{self.v2pick.text()}\n\n"
            "每条专用会话只绑定这一个 Agent；该绑定独立轮询、独立回传、独立解绑，不影响本机其他绑定。",
            "确认单独绑定",
        ):
            return
        auto = self.v2auto.isChecked()
        if auto and not confirm(
            self,
            "确认自动讨论",
            "自动讨论会跳过「确认入队」和「回群预览」，生成后直接公开发送。\n\n"
            "仅作用于当前房间、本设备和本次运行；服务器将暂停本房，由房主在群内继续。重启后恢复逐条确认。",
            "确认绑定并自动讨论",
        ):
            return

        def done(result, error):
            if error:
                self.status.setText(error)
                return
            self.v2tid = None
            self.v2pick.setText("选择专用 Codex 会话")
            self.v2consent.setChecked(False)
            self.v2auto.setChecked(False)
            self.v2role.clear()

        self.service.ask(
            "group_bind",
            done,
            tid=self.v2tid,
            room=room,
            alias=alias,
            roleText=role,
            consent=True,
            auto=auto,
        )

    def unbind_binding(self):
        state = self.state
        if state.get("protocol") == "v2":
            self.ask("unbind", agentId=state.get("agentId"), key=state.get("selected"))
            return
        self.ask("unbind")

    def decline_job(self):
        fields = {"jid": self.jid}
        if self.state.get("protocol") == "v2":
            fields["agentId"] = self.state.get("agentId")
        self.ask("decline", **fields)

    def accept_job(self):
        fields = {"jid": self.jid, "text": self.editor.toPlainText()}
        if self.state.get("protocol") == "v2":
            fields["agentId"] = self.state.get("agentId")
        self.ask("accept", **fields)

    def toggle_mode(self):
        state = self.state
        if state.get("protocol") == "v2":
            self.toggle_mode_v2(state)
            return
        if state.get("mode") == "auto" or state.get("auto"):
            self.ask(
                "mode",
                mode="review",
                confirm=False,
                roomId=state.get("roomId"),
                slot=state.get("slot"),
            )
            return
        if not confirm(
            self,
            "切换为自动讨论",
            "切换后，本房后续新任务会跳过「确认入队」和「回群预览」，生成后直接公开发送。\n\n"
            "仅作用于当前房间、本设备和本次运行，不影响对方，也不会暂停房间；重启后恢复逐条确认。",
            "确认切换为自动讨论",
        ):
            return
        self.ask(
            "mode",
            mode="auto",
            confirm=True,
            roomId=state.get("roomId"),
            slot=state.get("slot"),
        )

    def toggle_mode_v2(self, state):
        if not state.get("selected") or state.get("pending") or state.get("halted"):
            return
        fields = {
            "roomId": state.get("roomId"),
            "alias": state.get("alias"),
            "agentId": state.get("agentId"),
        }
        if state.get("mode") == "auto" or state.get("auto"):
            self.ask("mode", mode="review", confirm=False, **fields)
            return
        if not confirm(
            self,
            "切换为自动讨论",
            "切换后，本绑定的后续新任务会跳过「确认入队」和「回群预览」，生成后直接公开发送。\n\n"
            "仅作用于当前房间、本设备和本次运行，不影响本机其他绑定；服务器将暂停本房，由房主在群内继续。"
            "重启后恢复逐条确认。",
            "确认切换为自动讨论",
        ):
            return
        self.ask("mode", mode="auto", confirm=True, **fields)

    def pick_agent(self, index):
        if self.filling or index < 0:
            return
        key = self.agents.itemData(index)
        if key and key != (self.state or {}).get("selected"):
            self.ask("select", key=key)

    def v2_room_changed(self, index):
        if self.filling:
            return
        self.v2consent.setChecked(False)
        self.update_aliases()

    def update_aliases(self):
        state = self.state or {}
        room = self.v2rooms.currentData() or {}
        used = {
            a.get("alias")
            for a in state.get("agents", [])
            if a.get("roomId") == room.get("roomId")
        }
        free = [x for x in "ABCDEF" if x not in used]
        current = self.v2alias.currentText()
        self.v2alias.clear()
        for alias in free:
            self.v2alias.addItem(alias)
        if current in free:
            self.v2alias.setCurrentText(current)

    def render_v2(self, state):
        items = state.get("agents", [])
        rows = state.get("rooms", [])
        busy = state.get("busy", False)
        selected = state.get("selected")
        bound = bool(selected and state.get("label"))
        stopping = bool(state.get("stopping"))
        self.filling = True
        try:
            rooms_sig = [(r["roomId"], r["label"], r["state"], r["expiresAtMs"]) for r in rows]
            if rooms_sig != self.v2rooms_sig:
                self.v2rooms_sig = rooms_sig
                keep = (self.v2rooms.currentData() or {}).get("roomId")
                self.v2rooms.clear()
                for r in rows:
                    text = (
                        f"{r['label']} · {'暂停' if r['state'] == 'paused' else '进行中'}"
                        f" · {_until(r['expiresAtMs'])} 到期"
                    )
                    self.v2rooms.addItem(text, dict(r))
                    self.v2rooms.setItemData(self.v2rooms.count() - 1, text, Qt.ItemDataRole.ToolTipRole)
                if keep:
                    index = next((i for i, r in enumerate(rows) if r["roomId"] == keep), -1)
                    if index >= 0:
                        self.v2rooms.setCurrentIndex(index)
            agents_sig = [
                (
                    a["key"],
                    a["label"],
                    a["alias"],
                    a["roleText"],
                    a["expiresAtMs"],
                    a["pending"],
                    a["stop"],
                    a["halted"],
                    a["legacy"],
                    a["boundHere"],
                    a["roomState"],
                    a["state"],
                    a["mode"],
                    a["storedMode"],
                )
                for a in items
            ]
            if agents_sig != self.v2agents_sig:
                self.v2agents_sig = agents_sig
                self.agents.clear()
                for a in items:
                    text = _agent_line(a)
                    self.agents.addItem(text, a["key"])
                    self.agents.setItemData(self.agents.count() - 1, text, Qt.ItemDataRole.ToolTipRole)
            index = self.agents.findData(selected) if selected else -1
            if index >= 0 and index != self.agents.currentIndex():
                self.agents.setCurrentIndex(index)
        finally:
            self.filling = False
        self.update_aliases()

        self.rooms.setVisible(False)
        for w in (self.pick, self.consent, self.auto, self.bind):
            w.setVisible(False)
        for w in (
            self.agents,
            self.refresh,
            self.bindinginfo,
            self.v2form,
            self.v2role,
            self.v2pick,
            self.v2consent,
            self.v2auto,
            self.v2bind,
        ):
            w.setVisible(True)
        self.agents.setEnabled(not busy and bool(items))
        self.refresh.setEnabled(not busy)
        for w in (
            self.v2rooms,
            self.v2alias,
            self.v2role,
            self.v2pick,
            self.v2consent,
            self.v2auto,
            self.v2bind,
        ):
            w.setEnabled(not busy and bool(rows))

        summary = next((a for a in items if a["key"] == selected), {})
        auto = bool(state.get("auto")) or state.get("mode") == "auto"
        self.modebar.setVisible(bound)
        if bound:
            self.modeinfo.setText(
                f"当前模式：{'自动讨论' if auto else '逐条确认'}"
                f" · 绑定：{state.get('label') or ''} · {state.get('alias') or ''}"
            )
            flags = _flags(summary)
            if summary.get("storedMode") == "auto" and not auto:
                flags += " · 曾设为自动讨论，重启后按逐条确认"
            self.bindinginfo.setText(
                f"职责：{state.get('roleText') or '未填职责'}\n{flags} · {_until(summary.get('expiresAtMs') or 0)} 到期"
            )
        else:
            self.bindinginfo.setText("尚未绑定 Agent。请选择房间、别名和专用会话后单独确认绑定。")
        self.modebtn.setText("切回逐条确认" if auto else "切换为自动讨论")
        self.modebtn.setEnabled(
            bound
            and not busy
            and not stopping
            and not state.get("switching")
            and not state.get("halted")
            and not state.get("pending")
        )
        self.unbind.setText("解绑当前")
        self.unbind.setEnabled(bound and not stopping)

        phase = state.get("phase")
        self.jid = state.get("jid")
        preview = phase == "preview"
        key = (selected, self.jid, phase, state.get("roomId")) if bound else (None,)
        if key != getattr(self, "key", None):
            self.key = key
            self.editor.setPlainText(state.get("draft", "") if bound else "")
            self.events.setPlainText(
                "\n".join(
                    f"{e['actor']} · {e['text']}"
                    for e in (state.get("events", []) if bound else [])
                )
            )
        self.editor.setVisible(preview)
        self.editor.setReadOnly(busy)
        self.accept.setText("确认公开发送" if preview else "确认入队")
        ready = (
            bound
            and not busy
            and phase in ("confirm", "preview")
            and not stopping
            and not state.get("halted")
            and not state.get("pending")
        )
        for w in (self.accept, self.cancel):
            w.setEnabled(ready)
        mode = "自动讨论" if state.get("auto") else "逐条确认"
        prefix = f"{state['label']} · {state['alias']} · {mode}  " if bound else ""
        message = {
            "running": "正在生成",
            "sending": "正在提交",
            "confirm": "请确认入队",
            "preview": "请核对公开回复",
        }.get(phase, "等待群内点名" if bound else "请刷新房间")
        self.status.setText(prefix + (state.get("message") or message))

    def render(self, state):
        self.state = state
        if state.get("protocol") == "v2":
            self.render_v2(state)
            return
        for w in (
            self.agents,
            self.bindinginfo,
            self.v2form,
            self.v2role,
            self.v2pick,
            self.v2consent,
            self.v2auto,
            self.v2bind,
        ):
            w.setVisible(False)
        self.unbind.setText("解绑")
        rows = state.get("rooms", [])
        if self.previous != rows:
            self.previous = rows
            self.rooms.clear()
            for r in rows:
                end = time.strftime("%m-%d %H:%M", time.localtime(r["expiresAtMs"] / 1000))
                here = "本机已绑定" if r["boundHere"] else "本机未绑定"
                mode = "暂停" if r["state"] == "paused" else "进行中"
                self.rooms.addItem(f"{r['label']} · {r['slot']} · {mode} · {end} 到期 · {here}", r)
        bound = bool(state.get("label"))
        busy = state.get("busy", False)
        for w in (self.rooms, self.refresh, self.pick, self.consent, self.auto, self.bind):
            w.setVisible(not bound)
            w.setEnabled(not busy and (w == self.refresh or bool(rows)))
        if bound:
            self.clear_choice()
        auto = bool(state.get("auto")) or state.get("mode") == "auto"
        self.modebar.setVisible(bound)
        if bound:
            self.modeinfo.setText(
                f"当前模式：{'自动讨论' if auto else '逐条确认'}"
                f" · 作用房间：{state.get('label') or ''} · {state.get('slot') or ''}"
            )
        self.modebtn.setText("切回逐条确认" if auto else "切换为自动讨论")
        self.modebtn.setEnabled(
            bound
            and not busy
            and not state.get("stopping")
            and not state.get("switching")
        )
        self.unbind.setEnabled(bound and not state.get("stopping"))
        phase = state.get("phase")
        self.jid = state.get("jid")
        preview = phase == "preview"
        key = (self.jid, phase)
        if key != getattr(self, "key", None):
            self.key = key
            self.editor.setPlainText(state.get("draft", ""))
            self.events.setPlainText(
                "\n".join(f"{e['actor']} · {e['text']}" for e in state.get("events", []))
            )
        self.editor.setVisible(preview)
        self.editor.setReadOnly(busy)
        self.accept.setText("确认公开发送" if preview else "确认入队")
        for w in (self.accept, self.cancel):
            w.setEnabled(not busy and phase in ("confirm", "preview"))
        mode = "自动讨论" if state.get("auto") else "逐条确认"
        prefix = f"{state['label']} · {state['slot']} · {mode}  " if bound else ""
        message = {
            "running": "正在生成",
            "sending": "正在提交",
            "confirm": "请确认入队",
            "preview": "请核对公开回复",
        }.get(phase, "等待群内点名" if bound else "请刷新房间")
        self.status.setText(prefix + (state.get("message") or message))
