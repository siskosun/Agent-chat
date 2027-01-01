"""Modeless controls for the active public discussion."""

import time
from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialog, QLineEdit, QPlainTextEdit, QWidget

from .common import Problem
from .compose import Picker, confirm
from .group_report import REPORT_PHASE_TEXT
from .group_turn import role_text
from .visual import GRAY, INK, RUST, box, btn, label, row


def _until(ms):
    return time.strftime("%m-%d %H:%M", time.localtime(ms / 1000))


AVAIL_TEXT = {
    "online": "设备在线",
    "offline": "本机已离线",
    "rechecking": "重连待核对",
    "revoked": "授权已撤销",
    None: "可用性未知",
}

TODO_STATE_TEXT = {
    "pending": "待回复",
    "later": "已暂缓",
    "accepted": "已交 Agent",
    "declined": "已拒发",
    "withdrawn": "已撤回",
    "done": "已公开",
    "expired": "已过期",
}

TODO_PHASE_TEXT = {
    "sending": "提交中",
    "unknown": "结果待核对",
    "published": "已公开发送",
    "submitted": "已交 Agent 等待结果",
    "staged": "草稿已暂存",
    "rejected": "未提交",
    "linked": "已关联本轮",
}

TODO_RECEIPT_TEXT = {
    "checking": "待送达或回执不明，正在核对（不会重复发送）",
    "unsubmitted": "原提交未入库",
    "delivered": "已送达",
    "invalid": "原回执已失效，请核对公开记录",
}

REPORT_PHASE_CHOICES = (
    ("started", "已开始"),
    ("progress", "进行中"),
    ("blocked", "已阻塞"),
    ("terminal", "已完成"),
)
REPORT_BASIS_CHOICES = (
    ("result", "结果"),
    ("not_reproduced", "未复现"),
    ("failed", "失败"),
)
REPORT_MODE_CHOICES = (
    ("review", "先预览"),
    ("final", "仅完成"),
    ("milestone", "约定里程碑"),
    ("live", "持续进度"),
    ("off", "关闭汇报"),
)
REPORT_PREVIEW_EMPTY = "本机预览：保存后在此核对将要公开的摘要（固定模板，仅本机显示）"


def _topic_short(a):
    """First 8 characters of a topic UUID for local display only; never sent anywhere."""
    ids = a.get("topicIds") or []
    return ids[0][:8] if a.get("collab") and ids and isinstance(ids[0], str) else ""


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
    if a.get("collab"):
        flags.append(AVAIL_TEXT.get(a.get("availability"), AVAIL_TEXT[None]))
    return " · ".join(flags)


def _agent_line(a):
    short = _topic_short(a)
    topic = f" · 话题 {short}" if short else ""
    return f"{a['label']} · {a['alias']} · {a['roleText'] or '未填职责'} · {_until(a['expiresAtMs'])} 到期{topic} · {_flags(a)}"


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
        # B04 per-topic controls; shown only for topic (collabV1) rooms and bindings.
        self.topicbox = QWidget()
        topic_line = row(self.topicbox)
        self.topiccombo = QComboBox()
        self.topiccombo.setMinimumHeight(34)
        self.topiccombo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.topiccombo.setMinimumContentsLength(10)
        self.topicinput = QLineEdit()
        self.topicinput.setPlaceholderText("粘贴话题编号（可从房间网页复制）")
        self.topicinput.setMinimumHeight(36)
        topic_line.addWidget(self.topiccombo, 2)
        topic_line.addWidget(self.topicinput, 3)
        layout.addWidget(self.topicbox)
        self.topicstate = label("", 13, GRAY, 500, True)
        layout.addWidget(self.topicstate)
        topic_actions = row()
        self.topicpick = btn("选择已有会话", self.choose_topic_thread, "link")
        self.topicnew = btn("我已新建并完成一次回复", self.watch_new)
        self.topicswitch = btn("使用所选会话", self.topic_action, "primary")
        topic_actions.addWidget(self.topicpick)
        topic_actions.addWidget(self.topicnew)
        topic_actions.addStretch()
        topic_actions.addWidget(self.topicswitch)
        layout.addLayout(topic_actions)
        # B13 resume guide: only missing items are listed; review page shows no guide.
        self.prepbox = QWidget()
        self.prepbox.setObjectName("prepbox")
        prep_line = row(self.prepbox)
        self.prepinfo = label("", 13, RUST, 500, True)
        self.prepinfo.setObjectName("prepinfo")
        self.prepback = btn("返回待办", self.close_resume, "link", h=30)
        self.prepback.setObjectName("prepback")
        prep_line.addWidget(self.prepinfo, 1)
        prep_line.addWidget(self.prepback)
        layout.addWidget(self.prepbox)
        self.prepbox.setVisible(False)
        # B05 private todos; hidden unless agentsV2 + collabV1 + bound (+ enabled for the box).
        self.inboxtoggle = btn("开启本房待办", self.todo_toggle, "link", h=30)
        layout.addWidget(self.inboxtoggle)
        self.inboxbox = QWidget()
        inbox_layout = box(self.inboxbox, pad=0, gap=5)
        self.inboxcombo = QComboBox()
        self.inboxcombo.setMinimumHeight(32)
        self.inboxcombo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.inboxcombo.setMinimumContentsLength(12)
        inbox_layout.addWidget(self.inboxcombo)
        self.inboxinfo = label("", 12, GRAY, 500, True)
        inbox_layout.addWidget(self.inboxinfo)
        self.inboxedit = QPlainTextEdit()
        self.inboxedit.setFixedHeight(52)
        self.inboxedit.setPlaceholderText("待办草稿（仅本机保存，确认后才公开发送）")
        inbox_layout.addWidget(self.inboxedit)
        inbox_line = row()
        self.inboxsave = btn("保存草稿（暂存）", self.todo_save, h=32)
        self.inboxagent = btn("交由本机 Agent 代答", self.todo_agent, h=32)
        inbox_line.addWidget(self.inboxsave)
        inbox_line.addWidget(self.inboxagent)
        inbox_line.addStretch()
        inbox_layout.addLayout(inbox_line)
        send_line = row()
        self.inboxsend = btn("确认公开发送", self.todo_send, "primary", h=32)
        self.inboxlater = btn("暂缓", self.todo_later, "link", h=30)
        self.inboxdecline = btn("拒发", self.todo_decline, "link", h=30)
        self.inboxwithdraw = btn("撤回", self.todo_withdraw, "link", h=30)
        self.inboxcheck = btn("核对原提交", self.todo_reconcile, "link", h=30)
        send_line.addWidget(self.inboxsend)
        send_line.addStretch()
        send_line.addWidget(self.inboxlater)
        send_line.addWidget(self.inboxdecline)
        send_line.addWidget(self.inboxwithdraw)
        send_line.addWidget(self.inboxcheck)
        inbox_layout.addLayout(send_line)
        self.inboxauto = QCheckBox("仅一次自动")
        self.inboxauto.setToolTip("仅对本条待办下一次由本机 Agent 生成的草稿自动公开发送一次；重启、要求变化、暂停或拒发后失效")
        inbox_layout.addWidget(self.inboxauto)
        layout.addWidget(self.inboxbox)
        self.inboxtoggle.setVisible(False)
        self.inboxbox.setVisible(False)
        # C03 progress reports; hidden unless agentsV2 + collabV1 + bound (+ enabled for the box).
        self.reporttoggle = btn("开启本房进展汇报", self.report_toggle, "link", h=30)
        self.reporttoggle.setObjectName("reporttoggle")
        layout.addWidget(self.reporttoggle)
        self.reportbox = QWidget()
        self.reportbox.setObjectName("reportbox")
        report_layout = box(self.reportbox, pad=0, gap=5)
        self.reportcombo = QComboBox()
        self.reportcombo.setObjectName("reportcombo")
        self.reportcombo.setMinimumHeight(32)
        self.reportcombo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.reportcombo.setMinimumContentsLength(10)
        report_layout.addWidget(self.reportcombo)
        self.reporttodos = QComboBox()
        self.reporttodos.setObjectName("reporttodos")
        self.reporttodos.setMinimumHeight(30)
        self.reporttodos.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.reporttodos.setMinimumContentsLength(10)
        report_layout.addWidget(self.reporttodos)
        self.reportstate = label("", 12, RUST, 500, True)
        self.reportstate.setObjectName("reportstate")
        report_layout.addWidget(self.reportstate)
        self.reportinfo = label("", 12, GRAY, 500, True)
        self.reportinfo.setObjectName("reportinfo")
        report_layout.addWidget(self.reportinfo)
        self.reporttarget = QLineEdit()
        self.reporttarget.setObjectName("reporttarget")
        self.reporttarget.setPlaceholderText("目标/标题（≤120 字，仅本人手填，勿填路径、凭据或私稿）")
        self.reporttarget.setMaxLength(120)
        self.reporttarget.setMinimumHeight(36)
        report_layout.addWidget(self.reporttarget)
        report_form = row()
        self.reportphase = QComboBox()
        self.reportphase.setObjectName("reportphase")
        for value, text in REPORT_PHASE_CHOICES:
            self.reportphase.addItem(text, value)
        self.reportbasis = QComboBox()
        self.reportbasis.setObjectName("reportbasis")
        for value, text in REPORT_BASIS_CHOICES:
            self.reportbasis.addItem(text, value)
        report_form.addWidget(label("阶段", 12, GRAY))
        report_form.addWidget(self.reportphase, 1)
        report_form.addWidget(label("依据", 12, GRAY))
        report_form.addWidget(self.reportbasis, 1)
        report_layout.addLayout(report_form)
        self.reportoutcomes = QPlainTextEdit()
        self.reportoutcomes.setObjectName("reportoutcomes")
        self.reportoutcomes.setFixedHeight(46)
        self.reportoutcomes.setPlaceholderText("成果：每行一条，≤6 行、每行 ≤280 字")
        report_layout.addWidget(self.reportoutcomes)
        self.reportblockers = QPlainTextEdit()
        self.reportblockers.setObjectName("reportblockers")
        self.reportblockers.setFixedHeight(46)
        self.reportblockers.setPlaceholderText("阻塞：每行一条，≤6 行、每行 ≤280 字")
        report_layout.addWidget(self.reportblockers)
        self.reporttime = label("更新时间：保存时取本机时钟（不伪造未来时间）", 12, GRAY, 500, True)
        self.reporttime.setObjectName("reporttime")
        report_layout.addWidget(self.reporttime)
        self.reportpreview = QPlainTextEdit()
        self.reportpreview.setObjectName("reportpreview")
        self.reportpreview.setReadOnly(True)
        self.reportpreview.setFixedHeight(92)
        self.reportpreview.setPlaceholderText(REPORT_PREVIEW_EMPTY)
        report_layout.addWidget(self.reportpreview)
        self.reportconsent = QCheckBox("我确认公开这一版摘要")
        self.reportconsent.setObjectName("reportconsent")
        self.reportconsent.setToolTip("未勾选并二次确认前不会提交本机待审摘要；每次新版本都需重新勾选")
        report_layout.addWidget(self.reportconsent)
        report_line = row()
        self.reportsave = btn("保存为本机待办（不发送）", self.report_save, h=32)
        self.reportsave.setObjectName("reportsave")
        self.reportreject = btn("拒发", self.report_reject, "link", h=30)
        self.reportreject.setObjectName("reportreject")
        report_line.addWidget(self.reportsave)
        report_line.addStretch()
        report_line.addWidget(self.reportreject)
        report_layout.addLayout(report_line)
        report_send = row()
        self.reportconfirm = btn("确认分享这一条", self.report_confirm, "primary", h=32)
        self.reportconfirm.setObjectName("reportconfirm")
        self.reportconfirm.setStyleSheet(
            "QPushButton {background:#156750;color:#FFFFFF;border:1px solid #156750;}"
            "QPushButton:disabled {background:#EBEFEB;color:#97A39F;border:1px solid #E4EAE5;}"
        )
        self.reportreconcile = btn("核对原提交", self.report_reconcile, "link", h=30)
        self.reportreconcile.setObjectName("reportreconcile")
        report_send.addWidget(self.reportconfirm)
        report_send.addStretch()
        report_send.addWidget(self.reportreconcile)
        report_layout.addLayout(report_send)
        report_mode = row()
        self.reportmode = QComboBox()
        self.reportmode.setObjectName("reportmode")
        for value, text in REPORT_MODE_CHOICES:
            self.reportmode.addItem(text, value)
        self.reportmodeapply = btn("调整汇报约定", self.report_mode_clicked, "link", h=30)
        self.reportmodeapply.setObjectName("reportmodeapply")
        report_mode.addWidget(label("约定", 12, GRAY))
        report_mode.addWidget(self.reportmode, 1)
        report_mode.addWidget(self.reportmodeapply)
        report_layout.addLayout(report_mode)
        self.reportplaninfo = label("", 12, RUST, 500, True)
        self.reportplaninfo.setObjectName("reportplaninfo")
        report_layout.addWidget(self.reportplaninfo)
        report_plan = row()
        self.reportplanconfirm = btn("确认扩大", self.report_plan_confirm, h=32)
        self.reportplanconfirm.setObjectName("reportplanconfirm")
        self.reportplanwithdraw = btn("撤回方案", self.report_plan_withdraw, "link", h=30)
        self.reportplanwithdraw.setObjectName("reportplanwithdraw")
        report_plan.addWidget(self.reportplanconfirm)
        report_plan.addStretch()
        report_plan.addWidget(self.reportplanwithdraw)
        report_plan.addStretch()
        report_layout.addLayout(report_plan)
        layout.addWidget(self.reportbox)
        self.reporttoggle.setVisible(False)
        self.reportbox.setVisible(False)
        from .work_page import WorkPanel

        self.work = WorkPanel(self, service)
        layout.addWidget(self.work)
        service.work_changed.connect(self.work.render)
        self.work.render(service.last_work or {})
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
        self.topiccombo.currentIndexChanged.connect(self.topic_choice_changed)
        self.inboxcombo.currentIndexChanged.connect(self.inbox_choice_changed)
        self.inboxedit.textChanged.connect(self._inbox_changed)
        self.inboxauto.toggled.connect(self.todo_auto_toggled)
        self.inbox_sig = None
        self.inbox_key = None
        self.inbox_dirty = False
        self.reportcombo.currentIndexChanged.connect(self.report_choice_changed)
        self.reporttodos.currentIndexChanged.connect(self.report_todo_changed)
        self.reportphase.currentIndexChanged.connect(self._report_form_changed)
        self.reportbasis.currentIndexChanged.connect(self._report_form_changed)
        self.reporttarget.textChanged.connect(self._report_form_changed)
        self.reportoutcomes.textChanged.connect(self._report_form_changed)
        self.reportblockers.textChanged.connect(self._report_form_changed)
        self.reportconsent.toggled.connect(self._report_consent_toggled)
        self.report_sig = None
        self.report_key = None
        self.report_loading = False
        self.report_dirty = False
        self.report_pending = None
        self.report_consent_version = None
        self.report_consent_rid = None
        self.report_consent_token = None
        self.report_cur_version = None
        self.previous = None
        self.v2previous = None
        self.resume = None
        self._resume_sig = None
        self._resume_selecting = False
        self._resume_sel_pending = False
        self.v2rooms_sig = None
        self.v2agents_sig = None
        self.v2tid = None
        self.topictid = None
        self.topictitle = ""
        self.topiccombo_sig = None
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

    def topic_choice_changed(self, index):
        if self.filling or (self.state or {}).get("protocol") != "v2":
            return
        self.render_v2(self.state)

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
        collab = bool(room and room.get("roomId") in (self.state.get("collabRooms") or []))
        topic_id = (self.topicinput.text() or "").strip()
        if not room or not alias or not self.v2consent.isChecked():
            self.status.setText("请选择房间、别名、专用会话并确认授权")
            return
        if collab:
            if not topic_id:
                self.status.setText("请粘贴话题编号")
                return
        elif not self.v2tid:
            self.status.setText("请选择房间、别名、专用会话并确认授权")
            return
        existing = next(
            (
                a
                for a in (self.state.get("agents") or [])
                if a.get("roomId") == room.get("roomId")
                and a.get("alias") == alias
                and a.get("collab")
                and not a.get("pending")
            ),
            None,
        )
        if collab and existing:
            body = (
                f"将为房间 {room['label']} 的别名 {alias} 追加话题关联。\n\n"
                f"话题短码：{topic_id[:8]}（仅本机显示，完整编号不外发）\n\n"
                "设备不在线或话题不可用时不会更改本地记录。"
            )
        elif collab:
            body = (
                f"将在房间 {room['label']} 以别名 {alias} 新增按话题关联的绑定。\n\n"
                f"职责：{role or '未填写'}（只作讨论背景，不代表任何权限）\n"
                f"话题短码：{topic_id[:8]}（完整编号只作为不透明引用发送给星环茶室）\n"
                f"专用会话：{self.v2pick.text() or '尚未选择，稍后在 Codex 新建并确认使用'}\n\n"
                "每个话题只对应本人和本设备的一条本机会话记录；绑定独立轮询、独立回传、独立解绑。"
            )
        else:
            body = (
                f"将在房间 {room['label']} 以别名 {alias} 新增一条独立绑定。\n\n"
                f"职责：{role or '未填写'}（只作讨论背景，不代表任何权限）\n"
                f"专用会话：{self.v2pick.text()}\n\n"
                "每条专用会话只绑定这一个 Agent；该绑定独立轮询、独立回传、独立解绑，不影响本机其他绑定。"
            )
        if not confirm(self, "新绑定单独确认", body, "确认单独绑定"):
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
            self.topictid = None
            self.topictitle = ""
            self.topicinput.clear()

        if collab:
            self.service.ask(
                "group_topic_bind",
                done,
                tid=None if existing else self.v2tid,
                room=room,
                alias=alias,
                roleText=role,
                consent=True,
                auto=auto,
                topicId=topic_id,
            )
            return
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

    def choose_topic_thread(self):
        side = self.v2alias.currentText() or "A"
        picker = Picker(self, self.service, side)
        if picker.exec() == QDialog.Accepted:
            self.topictid = picker.result_row["id"]
            self.topictitle = picker.result_row["title"][:40]
            self.v2consent.setChecked(False)
        picker.deleteLater()
        if self.topictid and (self.state or {}).get("protocol") == "v2":
            self.render_v2(self.state)

    def watch_new(self):
        state = self.state or {}
        if not state.get("agentId"):
            return
        self.ask("topic_watch", agentId=state.get("agentId"), on=True, reset=True)

    def _default_topic(self):
        state = self.state or {}
        recorded = {t["topicId"] for t in (state.get("topics") or [])}
        for topic_id in state.get("topicIds") or []:
            if topic_id not in recorded:
                return topic_id
        ids = state.get("topicIds") or []
        return ids[0] if ids else None

    def _topic_choice(self):
        item = self.topiccombo.currentData() if self.topiccombo.count() else None
        item = item if isinstance(item, dict) else {}
        kind = item.get("kind") or ""
        topic_id = item.get("topicId") or self._default_topic()
        tid = item.get("tid") if kind in ("new", "record") else None
        return topic_id, self.topictid or tid, kind

    def topic_action(self):
        state = self.state or {}
        bound = bool(state.get("selected") and state.get("label"))
        if not bound:
            room = self.v2rooms.currentData() or {}
            self.ask("topic_probe", roomId=room.get("roomId"))
            return
        topic_id, tid, kind = self._topic_choice()
        if kind == "resume":
            entry = self.topiccombo.currentData() if self.topiccombo.count() else {}
            self._resume_choose(entry if isinstance(entry, dict) else {})
            return
        if kind == "candidate":
            self.ask("topic_use", agentId=state.get("agentId"), jobId=state.get("jid"), topicId=topic_id)
            return
        if not topic_id or not tid:
            self.status.setText("请选择话题和本机会话")
            return
        if not self.v2consent.isChecked():
            self.status.setText("请重新确认授权")
            return
        self.ask("topic_use", agentId=state.get("agentId"), topicId=topic_id, tid=tid, consent=True)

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
            if a.get("roomId") == room.get("roomId") and not a.get("collab")
        }
        free = [x for x in "ABCDEF" if x not in used]
        current = self.v2alias.currentText()
        self.v2alias.clear()
        for alias in free:
            self.v2alias.addItem(alias)
        if current in free:
            self.v2alias.setCurrentText(current)

    @staticmethod
    def _session_suffix(state):
        if not state.get("collab"):
            return ""
        session = state.get("session") or {}
        if not session.get("tid"):
            return " · 实际会话：未选定"
        title = (session.get("title") or "").strip()
        return f" · 实际会话：{title or '未命名会话'}"

    def _topic_entries(self, state):
        topic = state.get("topic") or {}
        entries = []
        if topic.get("status") == "ambiguous":
            for c in topic.get("candidates") or []:
                entries.append(
                    (
                        f"候选话题 {c['short']} · {c.get('title') or '未命名会话'}",
                        {"kind": "candidate", "topicId": c["topicId"], "tid": c["tid"]},
                    )
                )
            return entries
        for t in state.get("topics") or []:
            entries.append(
                (
                    f"话题 {t['short']} · {t.get('title') or '已选会话'}",
                    {"kind": "record", "topicId": t["topicId"], "tid": t["tid"]},
                )
            )
        for topic_id in state.get("topicIds") or []:
            if not any(e[1]["topicId"] == topic_id for e in entries):
                entries.append(
                    (
                        f"话题 {topic_id[:8]} · 尚未选择会话",
                        {"kind": "topic", "topicId": topic_id},
                    )
                )
        watch = state.get("watch") or {}
        if watch.get("active"):
            recorded_tids = {t["tid"] for t in state.get("topics") or []}
            for s in watch.get("seen") or []:
                if s["tid"] in recorded_tids:
                    continue
                entries.append(
                    (
                        f"检测到的新会话 · {s.get('title') or s['tid'][-6:]}",
                        {"kind": "new", "tid": s["tid"], "title": s.get("title") or ""},
                    )
                )
        return entries

    def _topic_text(self, state):
        topic = state.get("topic") or {}
        status = topic.get("status")
        session = state.get("session") or {}
        watch = state.get("watch") or {}
        parts = []
        if state.get("gated"):
            parts.append(state.get("gateMessage") or "已停止新生成，请求已保留")
        if status == "ambiguous":
            names = "、".join(
                f"话题 {c['short']} · {c.get('title') or '未命名会话'}"
                for c in (topic.get("candidates") or [])
            )
            parts.append("本 Agent 关联多个话题会话，请选择本次使用哪一个（不会自动挑最近会话）：" + names)
        elif status == "none" or not session.get("tid"):
            parts.append(
                "该话题尚无本机会话：① 打开 Codex 桌面端并登录 ② 新建会话 "
                "③ 发送一句虚构短消息并等一次回复，再点「我已新建并完成一次回复」。"
            )
        else:
            parts.append("实际会话：" + (session.get("title") or "未命名会话"))
            parts.append("选择已有会话：该会话有本地历史，本提示不保证 Codex 忽略历史；只有本轮 JSON 材料是本轮要求。")
        if watch.get("active"):
            recorded_tids = {t["tid"] for t in state.get("topics") or []}
            fresh = [s for s in watch.get("seen") or [] if s["tid"] not in recorded_tids]
            if fresh:
                parts.append(
                    "检测到新会话："
                    + "、".join(s.get("title") or s["tid"][-6:] for s in fresh)
                    + "（请选择后点「确认使用」，不会自动绑定）"
                )
            elif not recorded_tids or status == "none" or not session.get("tid"):
                parts.append("正在等待新的 Codex 会话出现…")
        return "\n".join(parts)

    def _render_topic(self, state, bound, collab, busy, rows):
        room_id = state.get("roomId") if bound else (self.v2rooms.currentData() or {}).get("roomId")
        probed = room_id in (state.get("collabRooms") or [])
        if not bound:
            for w in (self.topicpick, self.topicnew, self.topiccombo):
                w.setVisible(False)
            self.topicbox.setVisible(probed)
            self.topicstate.setVisible(True)
            self.topicswitch.setVisible(True)
            self.topicswitch.setText("检测话题支持")
            self.topicswitch.setEnabled(not busy and bool(rows) and not state.get("pending"))
            self.topicstate.setText(
                "该房间支持话题绑定：请粘贴话题编号、选择本机会话（或绑定后在 Codex 新建），勾选授权后绑定。"
                if probed
                else "若房间支持话题绑定，请先点「检测话题支持」；普通绑定不受影响。"
            )
            return
        for w in (self.topicbox, self.topicstate, self.topicpick, self.topicnew, self.topicswitch, self.topiccombo):
            w.setVisible(collab)
        if not collab:
            return
        self.topicinput.setEnabled(not busy)
        entries = self._topic_entries(state)
        resume_choose = (
            self.resume is not None
            and self.resume.get("stage") == "choose"
            and room_id == self.resume.get("roomId")
        )
        if resume_choose:
            # Several valid sessions for this topic: the owner chooses explicitly, never guessed.
            entries = [
                (
                    (
                        f"候选 {c.get('alias') or ''} · 话题 {(self.resume.get('topicId') or '')[:8]}"
                        f" · {c.get('title') or '可用会话'}"
                    ),
                    {
                        "kind": "resume",
                        "key": c.get("key"),
                        "agentId": c.get("agentId"),
                        "tid": c.get("tid"),
                    },
                )
                for c in self.resume.get("candidates") or []
            ]
        sig = (state.get("selected"), tuple((text, str(data)) for text, data in entries))
        if sig != self.topiccombo_sig:
            self.topiccombo_sig = sig
            keep = self.topiccombo.currentData()
            self.filling = True
            try:
                self.topiccombo.clear()
                for text, data in entries:
                    self.topiccombo.addItem(text, data)
                    self.topiccombo.setItemData(
                        self.topiccombo.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
                idx = -1
                if isinstance(keep, dict):
                    for i in range(self.topiccombo.count()):
                        d = self.topiccombo.itemData(i)
                        if (
                            d.get("kind") == keep.get("kind")
                            and d.get("tid") == keep.get("tid")
                            and d.get("topicId") == keep.get("topicId")
                        ):
                            idx = i
                            break
                if idx < 0 and entries:
                    idx = 0
                    if (state.get("topic") or {}).get("status") != "ambiguous":
                        for i, (_, d) in enumerate(entries):
                            if d.get("kind") == "new":
                                idx = i
                                break
                if idx >= 0:
                    self.topiccombo.setCurrentIndex(idx)
            finally:
                self.filling = False
        self.topiccombo.setEnabled(not busy and self.topiccombo.count() > 0)
        item = self.topiccombo.currentData() if self.topiccombo.count() else None
        item = item if isinstance(item, dict) else {}
        kind = item.get("kind") or ""
        topic_status = (state.get("topic") or {}).get("status")
        gated = bool(state.get("gated"))
        blocked = busy or state.get("stopping") or state.get("halted")
        self.topicpick.setEnabled(not blocked and not gated)
        self.topicnew.setEnabled(not blocked and not gated)
        if resume_choose:
            self.topicswitch.setText("使用所选会话")
            self.topicswitch.setEnabled(
                not busy and kind == "resume" and not state.get("stopping")
            )
        elif topic_status == "ambiguous":
            self.topicswitch.setText("使用所选话题")
            self.topicswitch.setEnabled(not busy and kind == "candidate" and not state.get("stopping"))
        elif kind == "new" or kind == "record" or self.topictid:
            self.topicswitch.setText("确认使用")
            self.topicswitch.setEnabled(not blocked and not gated)
        else:
            self.topicswitch.setText("使用所选会话")
            self.topicswitch.setEnabled(False)
        self.topicstate.setText(self._topic_text(state))

    def render_v2(self, state):
        self.work.apply_group(state)
        items = state.get("agents", [])
        rows = state.get("rooms", [])
        busy = state.get("busy", False)
        selected = state.get("selected")
        bound = bool(selected and state.get("label"))
        stopping = bool(state.get("stopping"))
        collab = bool(state.get("collab"))
        gated = bool(state.get("gated"))
        topic = state.get("topic") or {}
        topic_status = topic.get("status")
        session = state.get("session") or {}
        needs = collab and (topic_status in ("none", "ambiguous") or not session.get("tid"))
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
                    self.v2rooms.setItemData(
                        self.v2rooms.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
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
                    a.get("collab"),
                    a.get("availability"),
                )
                for a in items
            ]
            if agents_sig != self.v2agents_sig:
                self.v2agents_sig = agents_sig
                self.agents.clear()
                for a in items:
                    text = _agent_line(a)
                    self.agents.addItem(text, a["key"])
                    self.agents.setItemData(
                        self.agents.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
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
        self.modebar.setVisible(bound and not needs)
        if bound:
            self.modeinfo.setText(
                f"当前模式：{'自动讨论' if auto else '逐条确认'}"
                f" · 绑定：{state.get('label') or ''} · {state.get('alias') or ''}"
                + self._session_suffix(state)
            )
            flags = _flags(summary)
            if summary.get("storedMode") == "auto" and not auto:
                flags += " · 曾设为自动讨论，重启后按逐条确认"
            info = (
                f"职责：{state.get('roleText') or '未填职责'}\n{flags} · "
                f"{_until(summary.get('expiresAtMs') or 0)} 到期"
            )
            if collab:
                short = "、".join(t[:8] for t in (state.get("topicIds") or [])) or "未关联"
                info += (
                    f" · 话题：{short} · 设备："
                    f"{AVAIL_TEXT.get(state.get('availability'), AVAIL_TEXT[None])}"
                )
            self.bindinginfo.setText(info)
        else:
            self.bindinginfo.setText("尚未绑定 Agent。请选择房间、别名和专用会话后单独确认绑定。")
        self.modebtn.setText("切回逐条确认" if auto else "切换为自动讨论")
        self.modebtn.setEnabled(
            bound
            and not needs
            and not busy
            and not stopping
            and not state.get("switching")
            and not state.get("halted")
            and not state.get("pending")
            and not gated
        )
        self.unbind.setText("解绑当前")
        self.unbind.setVisible(bound)
        self.unbind.setEnabled(bound and not stopping)

        phase = state.get("phase")
        self.jid = state.get("jid")
        preview = phase == "preview" and bound and not needs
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
        self.events.setVisible(bound and not needs)
        self.editor.setVisible(preview)
        self.editor.setReadOnly(busy)
        self.accept.setText("确认公开发送" if preview else "确认入队")
        ready = (
            bound
            and not needs
            and not busy
            and phase in ("confirm", "preview")
            and not stopping
            and not state.get("halted")
            and not state.get("pending")
            and not gated
        )
        for w in (self.accept, self.cancel):
            w.setVisible(bound and not needs)
            w.setEnabled(ready)
        self._render_topic(state, bound, collab, busy, rows)
        self._render_inbox(state, bound, collab, busy)
        self._render_report(state, bound, collab, busy)
        self._render_resume(state)
        mode = "自动讨论" if state.get("auto") else "逐条确认"
        prefix = f"{state['label']} · {state['alias']} · {mode}  " if bound else ""
        message = {
            "running": "正在生成",
            "sending": "正在提交",
            "confirm": "请确认入队",
            "preview": "请核对公开回复",
        }.get(phase, "等待群内点名" if bound else "请刷新房间")
        self.status.setText(prefix + (state.get("message") or message) + self._session_suffix(state))

    # -- B13 resume / return to the original question --------------------------

    def open_resume(self, result):
        if not isinstance(result, dict):
            return
        stage = result.get("stage")
        if stage not in ("session", "choose", "review"):
            return
        self.resume = {
            "roomId": result.get("roomId"),
            "todoId": result.get("todoId"),
            "topicId": result.get("topicId"),
            "stage": stage,
            "prep": result.get("prep"),
            "selected": result.get("candidate") if isinstance(result.get("candidate"), dict) else None,
            "candidates": deepcopy(result.get("candidates") or []),
        }
        self._resume_sig = None
        self._resume_selecting = False
        self._resume_sel_pending = False
        self._apply_resume()
        self._render_resume(self.state or {})
        self.show()
        self.raise_()
        self.activateWindow()

    def close_resume(self):
        self.resume = None
        self._resume_sig = None
        self.prepbox.setVisible(False)

    def _apply_resume(self):
        r = self.resume
        state = self.state or {}
        if not r or state.get("protocol") != "v2":
            return
        room_id = r.get("roomId")
        rooms = state.get("rooms") or []
        idx = next((i for i, x in enumerate(rooms) if x.get("roomId") == room_id), -1)
        if idx >= 0 and self.v2rooms.currentIndex() != idx and not state.get("busy"):
            self.v2rooms.setCurrentIndex(idx)
        if r.get("stage") in ("review", "choose"):
            keys = []
            sel = r.get("selected")
            if isinstance(sel, dict) and sel.get("key"):
                keys.append(sel["key"])
            keys += [c.get("key") for c in r.get("candidates") or [] if c.get("key")]
            known = {a.get("key") for a in state.get("agents") or []}
            keys = [k for k in keys if k in known]
            if keys and state.get("selected") != keys[0] and not self._resume_selecting:
                self._resume_selecting = True
                self.service.ask("group_select", self._resume_selected, key=keys[0])

    def _resume_selected(self, _result, _error):
        self._resume_selecting = False

    def _resume_recheck(self):
        r = self.resume
        if not r:
            return

        def done(result, error):
            if error:
                self.prepinfo.setText(error)
                return
            if isinstance(result, dict) and result.get("stage") in ("session", "choose", "review"):
                self.open_resume(result)
            elif isinstance(result, dict) and result.get("message"):
                self.prepinfo.setText(result["message"])

        self.service.ask("group_home_open", done, roomId=r.get("roomId"), todoId=r.get("todoId"))

    def _resume_choose(self, item):
        r = self.resume or {}
        if not r.get("roomId") or not r.get("todoId") or not item.get("key"):
            return

        def done(result, error):
            if error:
                self.prepinfo.setText(error)
                return
            if isinstance(result, dict) and result.get("stage") in ("session", "choose", "review"):
                self.open_resume(result)
            elif isinstance(result, dict) and result.get("message"):
                self.prepinfo.setText(result["message"])

        self.service.ask(
            "group_home_open", done, roomId=r["roomId"], todoId=r["todoId"], key=item["key"]
        )

    def _render_resume(self, state):
        r = self.resume
        if state.get("protocol") != "v2" or not r:
            self.prepbox.setVisible(False)
            return
        stage = r.get("stage")
        if stage == "review":
            self.prepbox.setVisible(False)
            room_id = r.get("roomId")
            todo_id = r.get("todoId")
            bar = state.get("inbox") or {}
            if bar.get("selected") == todo_id:
                # The resume target is on screen once; afterwards the owner is free to
                # switch to another todo without the page pulling the selection back.
                self._resume_sel_pending = True
            elif (
                state.get("roomId") == room_id
                and state.get("selected")
                and bar.get("enabled")
                and todo_id
                and not self._resume_sel_pending
                and any(t.get("todoId") == todo_id for t in bar.get("todos") or [])
            ):
                self._resume_sel_pending = True
                self.ask(
                    "todo_select",
                    todoId=todo_id,
                    roomId=state.get("roomId"),
                    agentId=state.get("agentId"),
                )
            return
        self.prepbox.setVisible(True)
        if stage == "choose":
            text = "有多个可用会话，请手动选择本次要用的一个"
        elif r.get("prep") == "bind":
            text = "继续原题还需：确认单独绑定并选择 Codex 会话"
        else:
            text = "继续原题还需：选择本次话题会话"
        self.prepinfo.setText(text)
        room_id = r.get("roomId")
        rooms = state.get("rooms") or []
        idx = next((i for i, x in enumerate(rooms) if x.get("roomId") == room_id), -1)
        if idx >= 0 and self.v2rooms.currentIndex() != idx and not state.get("busy"):
            self.v2rooms.setCurrentIndex(idx)
        if stage == "session" and r.get("prep") == "bind" and not self.topicinput.text().strip():
            self.topicinput.setText(r.get("topicId") or "")
        agents = [a for a in state.get("agents") or [] if a.get("roomId") == room_id]
        sig = (
            stage,
            state.get("selected"),
            (state.get("session") or {}).get("tid"),
            tuple((a["key"], a.get("pending"), tuple(a.get("topicIds") or [])) for a in agents),
        )
        if sig != self._resume_sig:
            self._resume_sig = sig
            if (
                stage == "session"
                and not state.get("busy")
                and any(
                    not a.get("pending")
                    and not a.get("stop")
                    and not a.get("halted")
                    and a.get("collab")
                    for a in agents
                )
            ):
                self._resume_recheck()

    # -- private todos (B05) ---------------------------------------------------

    def _todo_fields(self):
        state = self.state or {}
        return {"roomId": state.get("roomId"), "agentId": state.get("agentId")}

    def _todo_current(self):
        state = self.state or {}
        todos = (state.get("inbox") or {}).get("todos") or []
        todo_id = self.inboxcombo.currentData() if self.inboxcombo.count() else None
        return next((t for t in todos if t["todoId"] == todo_id), None)

    def _inbox_blocked(self, state=None):
        state = self.state if state is None else state
        state = state or {}
        return bool(
            state.get("busy")
            or state.get("stopping")
            or state.get("halted")
            or state.get("pending")
        )

    def _inbox_changed(self, *args):
        if self.filling or getattr(self, "inbox_loading", False):
            return
        self.inbox_dirty = True
        if (self.state or {}).get("protocol") == "v2":
            self._inbox_buttons(self._inbox_blocked())

    def _inbox_text(self, state, bar, todo):
        if todo is None:
            return "本房暂未读取到本人待办；草稿只保存在本机，确认后才公开发送。"
        lines = []
        topic = todo.get("topicShort") or ""
        if todo.get("question"):
            lines.append("原题：" + todo["question"])
        else:
            lines.append(f"原题未在本机缓存，请在星环网页或群内查看公开提问（话题 {topic}）")
        label = state.get("label") or ""
        alias = state.get("alias") or ""
        if todo.get("target") == "agent":
            who = todo.get("targetAlias") or "已选本机 Agent"
            lines.append(f"目标：本机 Agent {who} 代答（需已绑定本话题且在线）")
        else:
            lines.append(f"目标：本人（{label} · {alias}）公开发言")
        lines.append(
            f"可见人：本房间全部成员（公开发言）；若房间启用群同步，同一正文会出现在绑定的飞书群（{label}）"
        )
        parts = [f"待办 {todo.get('short') or ''}", f"状态：{TODO_STATE_TEXT.get(todo.get('state'), todo.get('state') or '')}"]
        parts.append(f"版本 v{todo.get('revision')}")
        if todo.get("expiresAtMs"):
            parts.append(f"期限 {_until(todo['expiresAtMs'])}")
        if todo.get("phase"):
            parts.append("阶段：" + TODO_PHASE_TEXT.get(todo["phase"], todo["phase"]))
        if todo.get("publicSeq") is not None:
            parts.append(f"公开 seq {todo['publicSeq']}")
        lines.append(" · ".join(parts))
        draft = todo.get("draft") or {}
        if draft.get("stagedUntilMs"):
            lines.append(f"暂存至 {_until(draft['stagedUntilMs'])}（不晚于房间与授权到期）")
        if todo.get("stale"):
            seqs = "、".join(str(s) for s in (todo.get("missing") or []))
            lines.append(
                f"草稿未含最新追加/替换（seq {seqs}），可继续按原稿确认或清除后重做"
                if seqs
                else "要求已变化，请核对后重新确认（重新保存草稿即按新版本确认）"
            )
        if todo.get("receipt"):
            lines.append("回执：" + TODO_RECEIPT_TEXT.get(todo["receipt"], todo["receipt"]))
        if bar.get("notice"):
            lines.append(bar["notice"])
        availability = state.get("availability")
        if state.get("collab") and (
            availability in ("offline", "rechecking")
            or (availability == "online" and state.get("gated"))
        ):
            lines.append("设备离线或待核对：人工回复与稍后处理仍可用；AI 入口已停用")
        if not bar.get("available", True):
            lines.append("服务端未启用待办能力或房间不可用，待办已暂停")
        if todo.get("state") in ("declined", "withdrawn", "expired"):
            lines.append("该待办已结束，本机草稿已清除")
        return "\n".join(lines)

    def _inbox_buttons(self, blocked):
        state = self.state or {}
        bar = state.get("inbox") or {}
        todo = self._todo_current()
        actions = list((todo or {}).get("actions") or [])
        availability = state.get("availability")
        # Offline/rechecking keeps manual reply/later/decline/withdraw; AI entries stay off.
        manual = bool(
            todo is not None
            and not blocked
            and not state.get("stopped")
            and bar.get("available", True)
            and not bar.get("paused")
            and bar.get("state") == "active"
            and availability in ("online", "offline", "rechecking")
        )
        ai = bool(
            manual
            and availability == "online"
            and not state.get("gated")
            and not (state.get("home") or {}).get("offline")
            and (state.get("home") or {}).get("ai_allowed") is not False
        )
        draft = (todo or {}).get("draft") or {}
        text = self.inboxedit.toPlainText().strip()
        self.inboxedit.setReadOnly(bool(blocked) or "reply" not in actions)
        self.inboxsave.setEnabled(bool(todo is not None and "reply" in actions and not blocked))
        self.inboxagent.setEnabled(bool(ai and "useAgent" in actions))
        self.inboxsend.setEnabled(
            bool(
                manual
                and "reply" in actions
                and not (todo or {}).get("stale")
                and (text or draft.get("text"))
            )
        )
        self.inboxlater.setEnabled(bool(manual and "later" in actions))
        self.inboxdecline.setEnabled(bool(manual and "decline" in actions))
        self.inboxwithdraw.setEnabled(bool(manual and "withdraw" in actions))
        self.inboxcheck.setEnabled(
            bool(
                todo is not None
                and not blocked
                and bar.get("available", True)
                and todo.get("state") not in ("declined", "withdrawn", "expired", "done")
            )
        )
        self.inboxauto.blockSignals(True)
        self.inboxauto.setChecked(bool((todo or {}).get("autoOnce")))
        self.inboxauto.blockSignals(False)
        self.inboxauto.setEnabled(bool(ai and "useAgent" in actions))

    def _render_inbox(self, state, bound, collab, busy):
        bar = state.get("inbox") or {}
        show = bool(bound and collab and state.get("selected") and state.get("label"))
        enabled = bool(bar.get("enabled"))
        self.inboxtoggle.setVisible(show)
        if not show:
            self.inboxbox.setVisible(False)
            self.inbox_sig = None
            self.inbox_key = None
            return
        blocked = busy or bool(state.get("stopping")) or bool(state.get("halted")) or bool(state.get("pending"))
        self.inboxtoggle.setText("关闭本房待办" if enabled else "开启本房待办")
        self.inboxtoggle.setEnabled(not blocked)
        self.inboxbox.setVisible(enabled)
        if not enabled:
            self.inbox_sig = None
            self.inbox_key = None
            return
        todos = bar.get("todos") or []
        sig = (
            state.get("selected"),
            bar.get("selected"),
            bar.get("notice"),
            bar.get("available"),
            bar.get("paused"),
            tuple(
                (
                    t["todoId"],
                    t["state"],
                    t["revision"],
                    t.get("phase"),
                    t.get("publicSeq"),
                    t.get("stale"),
                    tuple(t.get("missing") or []),
                    t.get("autoOnce"),
                    t.get("receipt"),
                    t.get("target"),
                    t.get("targetAlias"),
                    bool(t.get("draft")),
                    (t.get("draft") or {}).get("origin"),
                    (t.get("draft") or {}).get("stagedUntilMs"),
                    (t.get("draft") or {}).get("text"),
                )
                for t in todos
            ),
        )
        if sig != self.inbox_sig:
            self.inbox_sig = sig
            self.inbox_loading = True
            try:
                self.inboxcombo.clear()
                for i, t in enumerate(todos):
                    text = (
                        f"待办 {i + 1}/{len(todos)} · "
                        f"{TODO_STATE_TEXT.get(t['state'], t['state'])} · 话题 {t.get('topicShort') or ''}"
                    )
                    self.inboxcombo.addItem(text, t["todoId"])
                    self.inboxcombo.setItemData(
                        self.inboxcombo.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
                idx = next(
                    (i for i, t in enumerate(todos) if t["todoId"] == bar.get("selected")), -1
                )
                if idx < 0 and todos:
                    idx = 0
                if idx >= 0:
                    self.inboxcombo.setCurrentIndex(idx)
            finally:
                self.inbox_loading = False
        self.inboxcombo.setEnabled(not blocked and len(todos) > 0)
        todo = self._todo_current()
        self.inboxinfo.setText(self._inbox_text(state, bar, todo))
        key = (
            state.get("selected"),
            todo["todoId"] if todo else None,
            todo.get("revision") if todo else None,
        )
        if key != self.inbox_key:
            self.inbox_key = key
            self.inbox_dirty = False
            self._inbox_buttons(blocked)
            self.inbox_loading = True
            try:
                self.inboxedit.setPlainText(((todo or {}).get("draft") or {}).get("text", ""))
            finally:
                self.inbox_loading = False
        self._inbox_buttons(blocked)

    def inbox_choice_changed(self, index):
        if self.filling or getattr(self, "inbox_loading", False):
            return
        if (self.state or {}).get("protocol") != "v2":
            return
        todo_id = self.inboxcombo.currentData()
        if todo_id and todo_id != ((self.state or {}).get("inbox") or {}).get("selected"):
            self.ask("todo_select", todoId=todo_id, **self._todo_fields())

    def todo_toggle(self):
        state = self.state or {}
        bar = state.get("inbox") or {}
        if not (state.get("selected") and state.get("label") and state.get("collab")):
            return
        self.ask("todo_enable", on=not bar.get("enabled"), **self._todo_fields())

    def todo_save(self):
        todo = self._todo_current()
        if not todo:
            return
        self.inbox_dirty = False
        self.ask(
            "todo_save",
            todoId=todo["todoId"],
            text=self.inboxedit.toPlainText(),
            **self._todo_fields(),
        )

    def todo_agent(self):
        todo = self._todo_current()
        if not todo:
            return
        state = self.state or {}
        self.ask(
            "todo_decide",
            todoId=todo["todoId"],
            action="useAgent",
            rev=todo["revision"],
            agentId=state.get("agentId"),
            **self._todo_fields(),
        )

    def todo_send(self):
        todo = self._todo_current()
        if not todo:
            return
        self.ask(
            "todo_decide",
            todoId=todo["todoId"],
            action="reply",
            rev=todo["revision"],
            text=self.inboxedit.toPlainText(),
            **self._todo_fields(),
        )

    def _todo_decide(self, action):
        todo = self._todo_current()
        if not todo:
            return
        self.ask(
            "todo_decide",
            todoId=todo["todoId"],
            action=action,
            rev=todo["revision"],
            **self._todo_fields(),
        )

    def todo_later(self):
        self._todo_decide("later")

    def todo_decline(self):
        self._todo_decide("decline")

    def todo_withdraw(self):
        self._todo_decide("withdraw")

    def todo_reconcile(self):
        todo = self._todo_current()
        if not todo:
            return
        self.ask("todo_reconcile", todoId=todo["todoId"], **self._todo_fields())

    def todo_auto_toggled(self, checked):
        if self.filling or getattr(self, "inbox_loading", False):
            return
        todo = self._todo_current()
        if not todo:
            return
        if checked:
            if not confirm(
                self,
                "确认仅一次自动",
                "将只对本条待办下一次由本机 Agent 生成的草稿自动公开发送一次。\n\n"
                "仅本机本次运行有效：重启、要求变化、暂停、打断或拒发后自动失效；"
                "手动草稿永不自动发送。",
                "确认仅一次自动",
            ):
                self._inbox_buttons(self._inbox_blocked())
                return
            self.ask(
                "todo_auto",
                todoId=todo["todoId"],
                on=True,
                confirm=True,
                **self._todo_fields(),
            )
            return
        self.ask("todo_auto", todoId=todo["todoId"], on=False, **self._todo_fields())

    # -- progress reports (C03) ------------------------------------------------

    def _report_view_now(self):
        view = (self.state or {}).get("report")
        return view if isinstance(view, dict) else {}

    def _report_blocked(self, state=None, busy=None):
        state = self.state if state is None else state
        state = state or {}
        return bool(
            busy
            or state.get("busy")
            or state.get("stopping")
            or state.get("halted")
            or state.get("pending")
        )

    def _report_current(self, view=None):
        view = self._report_view_now() if view is None else view
        return next((t for t in (view.get("todos") or []) if t.get("current")), None)

    def _report_form_sig(self):
        phase = self.reportphase.currentData() or "progress"
        basis = self.reportbasis.currentData() if phase == "terminal" else None
        outcomes = "\n".join(
            line.strip() for line in self.reportoutcomes.toPlainText().splitlines() if line.strip()
        )
        blockers = "\n".join(
            line.strip() for line in self.reportblockers.toPlainText().splitlines() if line.strip()
        )
        return (self.reporttarget.text().strip(), phase, basis, outcomes, blockers)

    @staticmethod
    def _report_todo_sig(todo):
        outcomes = [b[3:] for b in (todo.get("bullets") or []) if b.startswith("成果：")]
        blockers = [b[3:] for b in (todo.get("bullets") or []) if b.startswith("阻塞：")]
        phase = todo.get("phase")
        basis = todo.get("terminalBasis") if phase == "terminal" else None
        return (
            (todo.get("heading") or "").strip(),
            phase,
            basis,
            "\n".join(outcomes),
            "\n".join(blockers),
        )

    @staticmethod
    def _report_set_combo(combo, value):
        idx = combo.findData(value)
        if idx < 0:
            return
        combo.blockSignals(True)
        combo.setCurrentIndex(idx)
        combo.blockSignals(False)

    @staticmethod
    def _report_row_text(row):
        parts = [f"汇报 {row.get('short', '')}", row.get("modeText") or row.get("mode") or ""]
        state = row.get("state")
        if state == "frozen":
            parts.append("已冻结")
        elif state == "expired":
            parts.append("已到期")
        parts.append(row.get("outboundText") or "")
        if not row.get("verified"):
            parts.append("未核实")
        if row.get("quarantined"):
            parts.append("回执不明")
        if row.get("pendingPlan"):
            parts.append("待确认方案")
        parts.append(f"v{row.get('policyVersion')}")
        parts.append(f"{_until(row.get('effectiveExpiresAtMs') or 0)} 到期")
        return " · ".join(p for p in parts if p)

    @staticmethod
    def _report_todo_text(todo):
        version = todo.get("artifactVersion")
        head = f"待审结论 v{version}（原工作版本）"
        state = todo.get("state")
        if state == "rejected":
            tail = "已拒发" + (" · 已被新工作版本取代" if todo.get("stale") else "")
            return head + " · " + tail
        if todo.get("stale"):
            return head + " · 已被新工作版本取代"
        if state == "pending":
            if todo.get("policyStale"):
                return head + " · 策略已变化"
            if todo.get("returned"):
                return head + (" · 已退回待审，待本人确认" if todo.get("current") else " · 非当前 · 已退回待审")
            return head + (" · 待确认" if todo.get("current") else " · 非当前")
        if state == "rejected":
            return head + " · 已拒发"
        if state == "sent":
            return head + " · 已确认发送"
        return head + f" · {state or '已清除'}"

    @staticmethod
    def _report_time_text(todo):
        if todo and todo.get("occurredAt"):
            return (
                f"更新时间：{_until(todo['occurredAt'])}（版本 v{todo['artifactVersion']}，"
                "保存或修改时取本机时钟）"
            )
        return "更新时间：保存时取本机时钟（不伪造未来时间）"

    @staticmethod
    def _report_info_text(view, detail):
        if not detail:
            return view.get("notice") or "尚无本人汇报约定；请先在网页创建并绑定本机 Agent 与话题"
        lines = [
            (
                f"话题 {detail.get('topicShort') or ''} · Agent {detail.get('agentAlias') or ''} · "
                f"群/房间 {detail.get('roomLabel') or ''}（短码 {detail.get('roomShort') or ''}）"
            ),
            f"实际线程：{detail.get('threadTitle') or '未核实'}（仅本机显示，不回传）",
            (
                f"到期 {_until(detail.get('expiresAtMs') or 0)} · 有效到期 "
                f"{_until(detail.get('effectiveExpiresAtMs') or 0)} · 策略 v{detail.get('policyVersion')}"
            ),
            (
                f"约定：{detail.get('modeText') or ''} · {detail.get('triggerText') or ''} · "
                f"受众 {detail.get('effectiveAudience') or ''} · {detail.get('outboundText') or ''}"
            ),
        ]
        confirmed = detail.get("lastConfirmed")
        if isinstance(confirmed, dict):
            phase = REPORT_PHASE_TEXT.get(confirmed.get("phase"), confirmed.get("phase") or "")
            lines.append(
                f"上次已确认：{phase} · 轮次 {confirmed.get('round')} · "
                f"{_until(confirmed.get('occurredAtMs') or 0)} · 版本 v{confirmed.get('artifactVersion')} · "
                f"策略 v{confirmed.get('policyVersion')}"
            )
        else:
            lines.append("上次已确认：尚无已确认记录")
        lines.append(
            "核实：已核实来源与当前线程"
            if detail.get("verified")
            else "核实：" + (detail.get("verifyReason") or "来源或当前线程无法核实，仅生成本机候选方案，未授权")
        )
        lines.append("限制：" + (detail.get("limits") or ""))
        return "\n".join(lines)

    @staticmethod
    def _report_state_text(view, detail):
        parts = []
        notice = view.get("notice") or ""
        if notice:
            parts.append(notice)
        authored = view.get("authored") or []
        if authored:
            names = "；".join(
                f"{a.get('short', '')}（话题 {a.get('topicShort', '')} · {a.get('modeText', '')} · "
                f"{a.get('outboundText', '')} · 作者"
                f"{'已参与' if a.get('authorState') == 'active' else (a.get('authorState') or '')}）"
                for a in authored
            )
            parts.append("他人汇报（只读，不可在此提交或改约定）：" + names)
        return "\n".join(parts)

    def _report_fill_form(self, detail, todo):
        self.report_loading = True
        try:
            target, outcomes, blockers = "", [], []
            phase, basis = "progress", "result"
            if todo:
                target = todo.get("heading") or ""
                for bullet in todo.get("bullets") or []:
                    if bullet.startswith("阻塞："):
                        blockers.append(bullet[3:])
                    elif bullet.startswith("成果："):
                        outcomes.append(bullet[3:])
                if todo.get("phase") in ("started", "progress", "blocked", "terminal"):
                    phase = todo["phase"]
                if todo.get("terminalBasis") in ("result", "not_reproduced", "failed"):
                    basis = todo["terminalBasis"]
            self.reporttarget.setText(target)
            self.reportoutcomes.setPlainText("\n".join(outcomes))
            self.reportblockers.setPlainText("\n".join(blockers))
            self._report_set_combo(self.reportphase, phase)
            self._report_set_combo(self.reportbasis, basis)
            self.reporttime.setText(self._report_time_text(todo))
        finally:
            self.report_loading = False

    def _report_show_preview(self, todos):
        todo = None
        if todos:
            pick = self.reporttodos.currentData()
            todo = next((t for t in todos if t.get("artifactVersion") == pick), None)
            if todo is None:
                todo = next((t for t in todos if t.get("current")), None)
        text = ""
        if todo is not None:
            text = todo.get("preview") or ""
            if not text:
                if todo.get("state") == "rejected":
                    text = "该版本已拒发，无预览（不会自动重试）"
                elif todo.get("cleared"):
                    text = "未提交预览已清除，请重新保存"
                else:
                    text = "（此版本暂无预览）"
        if self.reportpreview.toPlainText() != text:
            self.reportpreview.setPlainText(text)

    def _report_buttons(self, blocked):
        view = self._report_view_now()
        actions = view.get("actions") or {}
        can_prepare = not blocked and bool(actions.get("can_prepare"))
        self.reporttarget.setReadOnly(not can_prepare)
        self.reportoutcomes.setReadOnly(not can_prepare)
        self.reportblockers.setReadOnly(not can_prepare)
        self.reportphase.setEnabled(can_prepare)
        self.reportbasis.setEnabled(can_prepare and self.reportphase.currentData() == "terminal")
        self.reportsave.setEnabled(can_prepare)
        self.reportreject.setEnabled(not blocked and bool(actions.get("can_reject")))
        self.reportconsent.setEnabled(not blocked and bool(actions.get("can_confirm")))
        self.reportconfirm.setEnabled(
            not blocked
            and bool(actions.get("can_confirm"))
            and self.reportconsent.isChecked()
            and not self.report_dirty
        )
        self.reportreconcile.setEnabled(not blocked and bool(actions.get("can_reconcile")))
        self.reportmode.setEnabled(not blocked and bool(actions.get("can_mode")))
        self.reportmodeapply.setEnabled(not blocked and bool(actions.get("can_mode")))
        self.reportplanconfirm.setEnabled(not blocked and bool(actions.get("can_confirm_plan")))
        self.reportplanwithdraw.setEnabled(not blocked and bool(actions.get("can_withdraw_plan")))

    def _report_form_changed(self, *args):
        if self.filling or self.report_loading:
            return
        if (self.state or {}).get("protocol") != "v2":
            return
        self.report_dirty = True
        self.reporttime.setText("更新时间：已修改，保存时更新为本机当前时间")
        self._report_buttons(self._report_blocked())

    def _report_consent_toggled(self, checked):
        if self.filling or self.report_loading:
            return
        self._report_buttons(self._report_blocked())

    def _render_report(self, state, bound, collab, busy):
        view = state.get("report") if isinstance(state.get("report"), dict) else {}
        show = bool(bound and collab and state.get("selected") and state.get("label"))
        enabled = bool(view.get("enabled"))
        self.reporttoggle.setVisible(show)
        if not show:
            self.reportbox.setVisible(False)
            self.report_sig = None
            self.report_key = None
            return
        blocked = self._report_blocked(state, busy)
        actions = view.get("actions") or {}
        self.reporttoggle.setText("关闭本房进展汇报" if enabled else "开启本房进展汇报")
        self.reporttoggle.setEnabled(bool(actions.get("can_toggle")) and not blocked)
        self.reportbox.setVisible(enabled)
        if not enabled:
            self.report_sig = None
            self.report_key = None
            return
        rows = view.get("reports") or []
        todos = view.get("todos") or []
        detail = view.get("detail") or None
        plan = view.get("plan") if isinstance(view.get("plan"), dict) else None
        sel = view.get("selected")
        sig = (
            state.get("selected"),
            sel,
            view.get("notice"),
            tuple(self._report_row_text(r) for r in rows),
            tuple(self._report_todo_text(t) for t in todos),
            plan.get("planId") if plan else None,
            plan.get("expired") if plan else None,
            plan.get("confirmable") if plan else None,
        )
        if sig != self.report_sig:
            self.report_sig = sig
            self.report_loading = True
            try:
                self.reportcombo.clear()
                for row in rows:
                    text = self._report_row_text(row)
                    self.reportcombo.addItem(text, row["reportId"])
                    self.reportcombo.setItemData(
                        self.reportcombo.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
                idx = next((i for i, r in enumerate(rows) if r["reportId"] == sel), -1)
                if idx >= 0:
                    self.reportcombo.setCurrentIndex(idx)
                keep = self.reporttodos.currentData()
                self.reporttodos.clear()
                for todo in todos:
                    text = self._report_todo_text(todo)
                    self.reporttodos.addItem(text, todo["artifactVersion"])
                    self.reporttodos.setItemData(
                        self.reporttodos.count() - 1, text, Qt.ItemDataRole.ToolTipRole
                    )
                cur_version = next(
                    (t["artifactVersion"] for t in todos if t.get("current")), None
                )
                if cur_version != self.report_cur_version:
                    # A new work version just became current: show it instead of an older todo.
                    self.report_cur_version = cur_version
                    pick = next((i for i, t in enumerate(todos) if t.get("current")), -1)
                else:
                    pick = next(
                        (i for i, t in enumerate(todos) if t.get("artifactVersion") == keep), -1
                    )
                    if pick < 0:
                        pick = next((i for i, t in enumerate(todos) if t.get("current")), -1)
                if pick < 0 and todos:
                    pick = 0
                if pick >= 0:
                    self.reporttodos.setCurrentIndex(pick)
            finally:
                self.report_loading = False
        self.reportcombo.setEnabled(not blocked and bool(rows))
        self.reporttodos.setEnabled(not blocked and bool(todos))
        self.reportinfo.setText(self._report_info_text(view, detail))
        self.reportstate.setText(self._report_state_text(view, detail))
        if plan:
            kind = "扩大自动分享" if plan.get("kind") == "widen_auto" else "含混指令（仅在网页处理）"
            info = (
                f"待确认方案 {plan.get('short')}：{kind} · 到期 {_until(plan.get('expiresAtMs') or 0)}"
                " · 未确认前不会扩大自动分享，也不会自动发出确认"
            )
            if plan.get("expired"):
                info += " · 方案已过期，请刷新后由本人重新选择"
            self.reportplaninfo.setText(info)
        else:
            self.reportplaninfo.setText("")
        for widget in (self.reportplaninfo, self.reportplanconfirm, self.reportplanwithdraw):
            widget.setVisible(bool(plan))
        current = next((t for t in todos if t.get("current")), None)
        token = (
            (state.get("selected"), sel, current["artifactVersion"], current.get("updatedAt"))
            if current
            else (state.get("selected"), sel, None, None)
        )
        if token != self.report_consent_token:
            self.report_consent_token = token
            self.reportconsent.blockSignals(True)
            self.reportconsent.setChecked(False)
            self.reportconsent.blockSignals(False)
        if (
            self.report_pending is not None
            and current is not None
            and self._report_todo_sig(current) == self.report_pending
        ):
            self.report_dirty = False
            self.report_pending = None
            self.reporttime.setText(self._report_time_text(current))
        key = (state.get("selected"), sel)
        if key != self.report_key:
            self.report_key = key
            self.report_dirty = False
            self.report_pending = None
            self._report_fill_form(detail, current)
        self._report_show_preview(todos)
        self._report_buttons(blocked)

    def report_choice_changed(self, index):
        if self.filling or self.report_loading:
            return
        if (self.state or {}).get("protocol") != "v2":
            return
        report_id = self.reportcombo.currentData()
        if report_id and report_id != self._report_view_now().get("selected"):
            self.ask("report_select", reportId=report_id)

    def report_todo_changed(self, index):
        if self.filling or self.report_loading:
            return
        self._report_show_preview(self._report_view_now().get("todos") or [])

    def report_toggle(self):
        state = self.state or {}
        if not (state.get("selected") and state.get("label") and state.get("collab")):
            return
        self.ask("report_enable", on=not self._report_view_now().get("enabled"))

    def report_save(self):
        view = self._report_view_now()
        report_id = view.get("selected")
        if not report_id:
            return
        phase = self.reportphase.currentData() or "progress"
        basis = self.reportbasis.currentData() if phase == "terminal" else None
        self.report_dirty = True
        self.report_pending = self._report_form_sig()
        self.ask(
            "report_prepare",
            reportId=report_id,
            target=self.reporttarget.text(),
            phase=phase,
            terminal_basis=basis,
            outcomes=self.reportoutcomes.toPlainText(),
            blockers=self.reportblockers.toPlainText(),
        )

    def report_confirm(self):
        view = self._report_view_now()
        report_id = view.get("selected")
        current = self._report_current(view)
        detail = view.get("detail") or {}
        if not report_id or not current:
            return
        if not self.reportconsent.isChecked():
            self.status.setText("请先勾选「我确认公开这一版摘要」")
            return
        audience = {"self": "仅自己", "room": "房间内可见", "group": "群内公开"}.get(
            detail.get("effectiveAudience"), detail.get("effectiveAudience") or ""
        )
        body = (
            f"将把本机待审摘要 v{current['artifactVersion']} 分享到约定范围：{audience}"
            f"（{detail.get('outboundText') or ''}）。\n\n"
            "摘要只含你手填的目标、阶段、成果、阻塞与更新时间，不含会话正文、路径或凭据。\n"
            "只发送这一条；不改变汇报模式，也不会恢复长期自动推送。"
        )
        if not confirm(self, "确认分享这一条", body, "确认分享这一条"):
            return
        self.ask(
            "report_confirm",
            reportId=report_id,
            artifactVersion=current["artifactVersion"],
            consent=True,
        )

    def report_reject(self):
        view = self._report_view_now()
        report_id = view.get("selected")
        current = self._report_current(view)
        if not report_id or not current:
            return
        self.ask("report_reject", reportId=report_id, artifactVersion=current["artifactVersion"])

    def report_mode_clicked(self, choice=None):
        view = self._report_view_now()
        report_id = view.get("selected")
        if choice is None and self.reportmode.count():
            choice = self.reportmode.currentData()
        if not report_id or choice not in ("review", "final", "milestone", "live", "off"):
            return
        if choice == "off" and not confirm(
            self,
            "关闭汇报",
            "关闭后将停止分享本约定的进展；不会暂停房间、绑定或正在进行的工作。\n\n"
            "未提交的预览不再排队，待审元数据与已提交记录保留，重新开启后按最新约定恢复。",
            "确认关闭汇报",
        ):
            return
        self.ask("report_mode", reportId=report_id, choice=choice)

    def report_reconcile(self):
        report_id = self._report_view_now().get("selected")
        if not report_id:
            return
        self.ask("report_reconcile", reportId=report_id)

    def report_plan_confirm(self):
        view = self._report_view_now()
        report_id = view.get("selected")
        plan = view.get("plan") if isinstance(view.get("plan"), dict) else None
        if not report_id or not plan:
            return
        body = (
            f"确认后将按方案 {plan.get('short')} 扩大自动分享范围。\n\n"
            "只有你本人主动确认才会扩大；不影响其他汇报约定，也可在确认前撤回方案。"
        )
        if not confirm(self, "确认扩大", body, "确认扩大"):
            return
        self.ask("report_plan_confirm", reportId=report_id)

    def report_plan_withdraw(self):
        report_id = self._report_view_now().get("selected")
        if not report_id:
            return
        self.ask("report_plan_withdraw", reportId=report_id)

    def render(self, state):
        self.state = state
        self.work.apply_group(state)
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
            self.topicbox,
            self.topicstate,
            self.topicpick,
            self.topicnew,
            self.topicswitch,
            self.inboxtoggle,
            self.inboxbox,
            self.reporttoggle,
            self.reportbox,
            self.prepbox,
        ):
            w.setVisible(False)
        self.inbox_sig = None
        self.inbox_key = None
        self.report_sig = None
        self.report_key = None
        for w in (self.events, self.accept, self.cancel, self.unbind):
            w.setVisible(True)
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
