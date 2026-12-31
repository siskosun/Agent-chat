"""Modeless controls for the active public discussion."""

import time

from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QPlainTextEdit, QWidget

from .compose import Picker, confirm
from .visual import GRAY, INK, RUST, box, btn, label, row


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
        self.refresh = btn("刷新房间", lambda: self.ask("refresh"), "link")
        line.addWidget(self.rooms, 1)
        line.addWidget(self.refresh)
        layout.addLayout(line)
        self.modebar = QWidget()
        mode_line = row(self.modebar)
        self.modeinfo = label("", 14, GRAY, 500, True)
        self.modebtn = btn("切换为自动讨论", self.toggle_mode)
        mode_line.addWidget(self.modeinfo, 1)
        mode_line.addWidget(self.modebtn)
        layout.addWidget(self.modebar)
        self.pick = btn("选择专用 Codex 会话", self.choose)
        self.consent = QCheckBox("我确认使用低权限专用会话，允许在此群公开回复")
        self.auto = QCheckBox("仅本房本次自动讨论，跳过入队确认和回群预览")
        self.bind = btn("绑定房间", self.bind_room, "primary")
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
            self.status,
            self.events,
            self.editor,
        ):
            layout.addWidget(widget)
        actions = row()
        self.unbind = btn("解绑", lambda: self.ask("unbind"))
        self.cancel = btn("取消答复", lambda: self.ask("decline", jid=self.jid))
        self.accept = btn("确认入队", self.accept_job, "primary")
        actions.addWidget(self.unbind)
        actions.addStretch()
        actions.addWidget(self.cancel)
        actions.addWidget(self.accept)
        layout.addLayout(actions)
        self.rooms.currentIndexChanged.connect(self.clear_choice)
        self.previous = None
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

    def accept_job(self):
        self.ask("accept", jid=self.jid, text=self.editor.toPlainText())

    def toggle_mode(self):
        state = self.state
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

    def render(self, state):
        self.state = state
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
