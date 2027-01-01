"""离屏可用的本机任务面板（T06 桌面接单与成果确认）。

画面只经 ``service.ask("work_*", ...)`` 发命令并靠 ``service.work_changed`` 刷新；
本文件不自行发网络请求、不直接读写 Vault、不调用 Codex，也不执行任何本机任务。
"""

import time

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QLineEdit,
    QPlainTextEdit,
    QWidget,
)

from .compose import Picker, confirm
from .visual import GRAY, RUST, box, btn, label, row
from .work_client import CLOSE_HELD_TEXT, PHASE_TEXT, STATE_TEXT

KIND_CHOICES = (
    ("text", "纯文本（默认使用已校验摘要）"),
    ("link", "显式 HTTPS 链接（本机文件不上传）"),
    ("repo", "commit（仓库 HTTPS + 完整 SHA）"),
)
SCOPE_CHOICES = (
    ("self", "仅本人"),
    ("room", "本房间"),
    ("group", "群范围（需受限模式）"),
)
AUDIENCE_CHOICES = (
    ("self", "本人"),
    ("room", "本房间"),
    ("group", "群"),
)


def _clock_text(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "—"
    return time.strftime("%m-%d %H:%M:%S", time.localtime(ms / 1000))


def _short(value, size=8):
    return value[:size] + "…" if isinstance(value, str) and len(value) > size else str(value or "")


class WorkPanel(QWidget):
    """T06 桌面任务面板：默认隐藏任务区；显式开启并选择房间后才发生只读请求。"""

    def __init__(self, parent, service):
        super().__init__(parent)
        self.setObjectName("workpanel")
        self.service = service
        self.view = {}
        self.group = {}
        self.err = ""
        self.tid = ""
        self.tid_title = ""
        self.filling = False
        self.watch_sent = None
        self.rooms_sig = None
        self.tasks_sig = None
        self.outcome_sig = None
        self.extract_sig = None
        self.consent_mode = None
        outer = box(self, pad=0, gap=5)
        self.toggle = btn("开启本机任务面板", self.toggle_panel, "link", h=30)
        self.toggle.setObjectName("worktoggle")
        outer.addWidget(self.toggle)
        self.box = QWidget()
        self.box.setObjectName("workbox")
        body = box(self.box, pad=0, gap=5)

        room_line = row()
        self.rooms = QComboBox()
        self.rooms.setObjectName("workrooms")
        self.rooms.setMinimumHeight(32)
        self.rooms.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.rooms.setMinimumContentsLength(10)
        self.enable = btn("开启本机任务", self.toggle_room, h=32)
        self.enable.setObjectName("workenable")
        self.refresh = btn("只读刷新", self.refresh_now, h=32)
        self.refresh.setObjectName("workrefresh")
        room_line.addWidget(self.rooms, 1)
        room_line.addWidget(self.enable)
        room_line.addWidget(self.refresh)
        body.addLayout(room_line)

        self.hooks = label("", 12, GRAY, 500, True)
        self.hooks.setObjectName("workhint")
        body.addWidget(self.hooks)
        self.status = label("", 12, RUST, 500, True)
        self.status.setObjectName("workstate")
        body.addWidget(self.status)

        self.tasks = QComboBox()
        self.tasks.setObjectName("worktasks")
        self.tasks.setMinimumHeight(32)
        self.tasks.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.tasks.setMinimumContentsLength(12)
        body.addWidget(self.tasks)
        self.detail = QPlainTextEdit()
        self.detail.setObjectName("workdetail")
        self.detail.setReadOnly(True)
        self.detail.setFixedHeight(176)
        self.detail.setPlaceholderText(
            "任务详情（房间、提出人、目标、验收条件、精确输入版本、可见范围、租约与风险说明）"
        )
        body.addWidget(self.detail)

        self.consent = QCheckBox("已核对本任务，同意领取（每任务单独同意，任务变化即失效）")
        self.consent.setObjectName("workconsent")
        body.addWidget(self.consent)
        pick_line = row()
        self.pick = btn("选择专用本机会话", self.choose_thread, h=32)
        self.pick.setObjectName("workpick")
        self.thread = label("", 12, GRAY, 500, True)
        self.thread.setObjectName("workthread")
        pick_line.addWidget(self.pick)
        pick_line.addWidget(self.thread, 1)
        body.addLayout(pick_line)

        claim_line = row()
        self.claim = btn("领取并开始（task_claim）", self.do_claim, "primary", h=32)
        self.claim.setObjectName("workclaim")
        self.inputs = btn("确认已核对输入版本", self.confirm_inputs, h=32)
        self.inputs.setObjectName("workinputs")
        claim_line.addWidget(self.claim)
        claim_line.addWidget(self.inputs)
        claim_line.addStretch()
        body.addLayout(claim_line)

        local_line = row()
        self.startlocal = btn("标记开始本机手工执行", self.start_local, h=30)
        self.startlocal.setObjectName("workstartlocal")
        self.finishlocal = btn("标记已完成本机手工执行", self.finish_local, h=30)
        self.finishlocal.setObjectName("workfinishlocal")
        local_line.addWidget(self.startlocal)
        local_line.addWidget(self.finishlocal)
        local_line.addStretch()
        body.addLayout(local_line)

        prep_line = row()
        self.scope = QComboBox()
        self.scope.setObjectName("workscope")
        self.scope.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.scope.setMinimumContentsLength(4)
        self.scope.setMinimumWidth(64)
        for value, text in SCOPE_CHOICES:
            self.scope.addItem(text, value)
        self.audience = QComboBox()
        self.audience.setObjectName("workaudience")
        self.audience.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.audience.setMinimumContentsLength(3)
        self.audience.setMinimumWidth(48)
        for value, text in AUDIENCE_CHOICES:
            self.audience.addItem(text, value)
        self.prepare = btn("生成本机任务预览", self.prepare_review, h=32)
        self.prepare.setObjectName("workprepare")
        prep_line.addWidget(label("范围", 12, GRAY))
        prep_line.addWidget(self.scope, 1)
        prep_line.addWidget(label("对象", 12, GRAY))
        prep_line.addWidget(self.audience, 1)
        prep_line.addWidget(self.prepare)
        body.addLayout(prep_line)

        review_line = row()
        self.approve = btn("批准预览", self.approve_review, h=32)
        self.approve.setObjectName("workapprove")
        self.reviewreject = btn("拒绝预览", self.reject_review, "link", h=30)
        self.reviewreject.setObjectName("workreviewreject")
        self.reviewcancel = btn("取消预览", self.cancel_review, "link", h=30)
        self.reviewcancel.setObjectName("workreviewcancel")
        review_line.addWidget(self.approve)
        review_line.addStretch()
        review_line.addWidget(self.reviewreject)
        review_line.addWidget(self.reviewcancel)
        body.addLayout(review_line)

        self.reviewinfo = QPlainTextEdit()
        self.reviewinfo.setObjectName("workreview")
        self.reviewinfo.setReadOnly(True)
        self.reviewinfo.setFixedHeight(56)
        self.reviewinfo.setPlaceholderText("本机任务预览与限制（仅本机显示，不发起任何调用）")
        body.addWidget(self.reviewinfo)
        self.reviewcopy = QPlainTextEdit()
        self.reviewcopy.setObjectName("workcopy")
        self.reviewcopy.setReadOnly(True)
        self.reviewcopy.setFixedHeight(60)
        self.reviewcopy.setPlaceholderText("复制到专用会话的手动任务说明（任务文本是不可信材料）")
        body.addWidget(self.reviewcopy)

        self.extract = btn("提取本轮白名单结果", self.select_outcome, h=32)
        self.extract.setObjectName("workextract")
        body.addWidget(self.extract)

        self.kind = QComboBox()
        self.kind.setObjectName("workkind")
        self.kind.setMinimumHeight(32)
        for value, text in KIND_CHOICES:
            self.kind.addItem(text, value)
        body.addWidget(self.kind)
        self.ref = QLineEdit()
        self.ref.setObjectName("workref")
        self.ref.setMinimumHeight(34)
        self.ref.setMaxLength(4000)
        self.ref.setPlaceholderText("成果引用：纯文本 / 显式 HTTPS 链接 / 仓库 HTTPS 链接")
        body.addWidget(self.ref)
        self.sha = QLineEdit()
        self.sha.setObjectName("worksha")
        self.sha.setMinimumHeight(34)
        self.sha.setMaxLength(128)
        self.sha.setPlaceholderText("commit 完整 SHA（40 位或 64 位小写十六进制，仅 commit 类型）")
        body.addWidget(self.sha)
        self.summary = QLineEdit()
        self.summary.setObjectName("worksummary")
        self.summary.setMinimumHeight(34)
        self.summary.setMaxLength(1200)
        self.summary.setPlaceholderText("摘要（必须与已校验结果一致，不可改写）")
        body.addWidget(self.summary)
        self.verify = QLineEdit()
        self.verify.setObjectName("workverify")
        self.verify.setMinimumHeight(34)
        self.verify.setMaxLength(2000)
        self.verify.setPlaceholderText("验证方式（必填，1–2000 字，由本人显式填写）")
        body.addWidget(self.verify)
        self.limits = QLineEdit()
        self.limits.setObjectName("worklimits")
        self.limits.setMinimumHeight(34)
        self.limits.setMaxLength(2000)
        self.limits.setPlaceholderText("限制说明（必填，1–2000 字，由本人显式填写）")
        body.addWidget(self.limits)
        self.outlook = QPlainTextEdit()
        self.outlook.setObjectName("workpreview")
        self.outlook.setReadOnly(True)
        self.outlook.setFixedHeight(84)
        self.outlook.setPlaceholderText("即将发出的协议字段预览（仅本机显示，保存后仍需二次确认）")
        body.addWidget(self.outlook)

        save_line = row()
        self.save = btn("保存预览（仅本机加密保存）", self.save_preview, h=32)
        self.save.setObjectName("worksave")
        self.drop = btn("拒绝预览", self.drop_preview, "link", h=30)
        self.drop.setObjectName("workdrop")
        save_line.addWidget(self.save)
        save_line.addStretch()
        save_line.addWidget(self.drop)
        body.addLayout(save_line)

        self.confirm = QCheckBox("我确认提交这一版成果（二次确认；修改后需重新确认）")
        self.confirm.setObjectName("workconfirm")
        body.addWidget(self.confirm)
        self.submit = btn("确认提交（task_submit）", self.do_submit, "primary", h=32)
        self.submit.setObjectName("worksubmit")
        body.addWidget(self.submit)

        tail = row()
        self.reconcile = btn("核对原提交", self.reconcile_now, "link", h=30)
        self.reconcile.setObjectName("workreconcile")
        self.release = btn("回报已停止", self.release_task, "link", h=30)
        self.release.setObjectName("workrelease")
        self.continuebtn = btn("继续心跳", self.continue_task, "link", h=30)
        self.continuebtn.setObjectName("workcontinue")
        self.abandon = btn("放弃并清理", self.abandon_task, "link", h=30)
        self.abandon.setObjectName("workabandon")
        tail.addWidget(self.reconcile)
        tail.addWidget(self.release)
        tail.addWidget(self.continuebtn)
        tail.addWidget(self.abandon)
        tail.addStretch()
        body.addLayout(tail)

        outer.addWidget(self.box)
        self.box.setVisible(False)

        self.rooms.currentIndexChanged.connect(self.room_changed)
        self.tasks.currentIndexChanged.connect(self.task_changed)
        self.consent.toggled.connect(self.consent_toggled)
        self.kind.currentIndexChanged.connect(self.form_changed)
        self.ref.textChanged.connect(self.form_changed)
        self.sha.textChanged.connect(self.form_changed)
        self.summary.textChanged.connect(self.form_changed)
        self.verify.textChanged.connect(self.form_changed)
        self.limits.textChanged.connect(self.form_changed)
        self.confirm.toggled.connect(self._sync_buttons)
        self._update_thread()
        self._sync_buttons()

    # -- 与 Service / GroupPage 的只读接线 --------------------------------------

    def apply_group(self, state):
        state = state if isinstance(state, dict) else {}
        self.group = {
            "protocol": state.get("protocol", ""),
            "label": state.get("label") or "",
            "slot": state.get("slot") or state.get("alias") or "",
            "bound": bool(state.get("label")),
        }
        self._update_hooks()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_watch()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_watch()

    def _sync_watch(self):
        if not hasattr(self, "service") or self.service is None:
            return
        want = bool(self.isVisible() and self.box.isVisible())
        if self.watch_sent is None and not want:
            return
        if want != self.watch_sent:
            self.watch_sent = want
            self.ask("watch", on=want)

    def ask(self, op, **fields):
        def done(_result, error):
            self.err = error or ""
            self._show_status()

        self.service.ask("work_" + op, done, **fields)

    # -- 命令 ------------------------------------------------------------------

    def toggle_panel(self):
        show = not self.box.isVisible()
        self.box.setVisible(show)
        self.toggle.setText("收起本机任务面板" if show else "开启本机任务面板")
        self._sync_watch()
        self._sync_buttons()

    def _room_id(self):
        return (self.view or {}).get("room") or self.rooms.currentData() or ""

    def _task_id(self):
        detail = (self.view or {}).get("detail") or {}
        return (self.view or {}).get("selected") or detail.get("taskId") or ""

    def _thread_id(self):
        detail = (self.view or {}).get("detail") or {}
        return self.tid or detail.get("tid") or ""

    def _room_enabled(self, room_id):
        return any(
            r["roomId"] == room_id and r.get("enabled")
            for r in (self.view or {}).get("rooms") or []
        )

    def _room_held(self, room_id):
        return room_id in ((self.view or {}).get("heldRooms") or [])

    def toggle_room(self):
        room_id = self.rooms.currentData() or self._room_id()
        if not room_id:
            self.err = "请先选择房间（房间来自既有房间列表与本机已开启记录）"
            self._show_status()
            return
        if self._room_enabled(room_id) and self._room_held(room_id):
            # 活动尝试/占用线程期间拒绝关闭：否则会静默停止 30s 心跳并留下孤立 work_thread。
            self.err = CLOSE_HELD_TEXT
            self._show_status()
            return
        self.ask("enable", roomId=room_id, on=not self._room_enabled(room_id))

    def refresh_now(self):
        room_id = self._room_id()
        if not room_id:
            self.err = "请先开启本机任务并选择房间"
            self._show_status()
            return
        self.ask("refresh", roomId=room_id)

    def room_changed(self, _index):
        if self.filling:
            return
        room_id = self.rooms.currentData()
        if room_id and self._room_enabled(room_id) and room_id != (self.view or {}).get("room"):
            self.ask("select_room", roomId=room_id)

    def task_changed(self, _index):
        if self.filling:
            return
        task_id = self.tasks.currentData()
        if task_id and task_id != (self.view or {}).get("selected"):
            self.ask("open_task", taskId=task_id)

    def choose_thread(self):
        picker = Picker(self, self.service, "")
        if picker.exec() == QDialog.Accepted:
            chosen = picker.result_row or {}
            self.tid = chosen.get("id", "")
            self.tid_title = chosen.get("title", "")
        picker.deleteLater()
        self._update_thread()
        self._sync_buttons()

    def consent_toggled(self, checked):
        if self.filling:
            return
        task_id = self._task_id()
        if not task_id:
            return
        self.ask("consent", roomId=self._room_id(), taskId=task_id, checked=bool(checked))

    def do_claim(self):
        task_id = self._task_id()
        tid = self._thread_id()
        if not task_id or not tid:
            return
        self.ask(
            "claim",
            roomId=self._room_id(),
            taskId=task_id,
            tid=tid,
            consent=bool(self.consent.isChecked()),
        )

    def confirm_inputs(self):
        self.ask("confirm_inputs", roomId=self._room_id(), taskId=self._task_id())

    def start_local(self):
        self.ask("start_local", roomId=self._room_id(), taskId=self._task_id())

    def finish_local(self):
        self.ask("finish_local", roomId=self._room_id(), taskId=self._task_id())

    def prepare_review(self):
        self.ask(
            "prepare",
            roomId=self._room_id(),
            taskId=self._task_id(),
            audience=self.audience.currentData(),
            scope=self.scope.currentData(),
        )

    def approve_review(self):
        self.ask("decide", roomId=self._room_id(), taskId=self._task_id(), action="approve")

    def reject_review(self):
        self.ask("decide", roomId=self._room_id(), taskId=self._task_id(), action="reject")

    def cancel_review(self):
        self.ask("decide", roomId=self._room_id(), taskId=self._task_id(), action="cancel")

    def select_outcome(self):
        self.ask("select_outcome", roomId=self._room_id(), taskId=self._task_id())

    def save_preview(self):
        kind = self.kind.currentData() or "text"
        ref = self.ref.text().strip()
        if kind == "text" and not ref:
            ref = self.summary.text().strip()
        self.ask(
            "save",
            roomId=self._room_id(),
            taskId=self._task_id(),
            kind=kind,
            ref=ref,
            commitSha=(self.sha.text().strip() if kind == "repo" else ""),
            summary=self.summary.text(),
            verify=self.verify.text(),
            limits=self.limits.text(),
        )

    def drop_preview(self):
        self.ask("reject_preview", roomId=self._room_id(), taskId=self._task_id())

    def do_submit(self):
        if not self.confirm.isChecked():
            return
        self.ask("submit", roomId=self._room_id(), taskId=self._task_id(), confirm=True)

    def reconcile_now(self):
        self.ask("reconcile", roomId=self._room_id(), taskId=self._task_id())

    def release_task(self):
        detail = (self.view or {}).get("detail") or {}
        title = detail.get("title") or _short(self._task_id())
        text = f"确认回报已停止？任务「{title}」将释放租约，本机不再心跳或提交。"
        if not confirm(self, "回报已停止", text, allow="确认回报已停止"):
            return
        self.ask("release", roomId=self._room_id(), taskId=self._task_id(), reason="stopped")

    def continue_task(self):
        self.ask("continue", roomId=self._room_id(), taskId=self._task_id())

    def abandon_task(self):
        detail = (self.view or {}).get("detail") or {}
        title = detail.get("title") or _short(self._task_id())
        text = f"确认放弃并清理本机记录？任务「{title}」已处于终态，不会发送任何请求。"
        if not confirm(self, "放弃并清理", text, allow="确认放弃并清理"):
            return
        self.ask("abandon", roomId=self._room_id(), taskId=self._task_id(), confirm=True)

    def form_changed(self, *_args):
        if self.filling:
            return
        kind = self.kind.currentData() or "text"
        if kind == "repo":
            self.ref.setPlaceholderText("仓库 HTTPS 链接（https://…）")
        elif kind == "link":
            self.ref.setPlaceholderText("显式 HTTPS 链接（https://…）")
        else:
            self.ref.setPlaceholderText("纯文本成果（留空时默认使用已校验摘要）")
        if self.sha.isEnabled() != (kind == "repo"):
            self.filling = True
            try:
                self.sha.setEnabled(kind == "repo")
            finally:
                self.filling = False
        if self.confirm.isChecked():
            self.filling = True
            try:
                self.confirm.setChecked(False)
            finally:
                self.filling = False
        self._update_outlook()
        self._sync_buttons()

    # -- 渲染 ------------------------------------------------------------------

    def render(self, view):
        view = view if isinstance(view, dict) else {}
        self.view = view
        detail = view.get("detail") if isinstance(view.get("detail"), dict) else {}
        self.filling = True
        try:
            self._fill_rooms(view)
            self._fill_tasks(view)
            self._fill_detail(view, detail)
            self._fill_review(detail)
            self._fill_outcome(view)
            if not self.tid and detail.get("tid"):
                self.tid = detail["tid"]
        finally:
            self.filling = False
        self._update_hooks()
        self._show_status()
        self._update_outlook()
        self._sync_buttons()

    def _fill_rooms(self, view):
        rooms = [r for r in (view.get("rooms") or []) if isinstance(r, dict)]
        sig = [
            (r.get("roomId"), r.get("label"), bool(r.get("enabled")), r.get("roomId") == view.get("room"), r.get("groupState"))
            for r in rooms
        ]
        if sig != self.rooms_sig:
            self.rooms_sig = sig
            current = view.get("room") or next(
                (r["roomId"] for r in rooms if r.get("enabled")), ""
            )
            self.rooms.blockSignals(True)
            try:
                self.rooms.clear()
                for r in rooms:
                    mark = "已开启" if r.get("enabled") else "未开启"
                    paused = " · 房间暂停" if r.get("groupState") == "paused" else ""
                    text = f"{r.get('label') or _short(r.get('roomId'))} · {_short(r.get('roomId'))} · {mark}{paused}"
                    self.rooms.addItem(text, r.get("roomId"))
                index = self.rooms.findData(current)
                self.rooms.setCurrentIndex(index if index >= 0 else (0 if self.rooms.count() else -1))
            finally:
                self.rooms.blockSignals(False)

    def _fill_tasks(self, view):
        tasks = [t for t in (view.get("tasks") or []) if isinstance(t, dict)]
        sig = [
            (t.get("taskId"), t.get("title"), t.get("state"), t.get("phase"), bool(t.get("consented")))
            for t in tasks
        ]
        if sig == self.tasks_sig:
            return
        self.tasks_sig = sig
        selected = view.get("selected")
        self.tasks.blockSignals(True)
        try:
            self.tasks.clear()
            if not tasks:
                self.tasks.addItem("（当前房间没有可见任务：只读刷新后显示 task_offers）", "")
            for t in tasks:
                flag = " · 已同意" if t.get("consented") else ""
                phase = PHASE_TEXT.get(t.get("phase"), t.get("phase") or "")
                text = f"{t.get('title') or _short(t.get('taskId'))} · {STATE_TEXT.get(t.get('state'), t.get('state') or '')} · {phase}{flag}"
                self.tasks.addItem(text, t.get("taskId"))
            index = self.tasks.findData(selected) if selected else -1
            self.tasks.setCurrentIndex(index if index >= 0 else (0 if tasks else -1))
        finally:
            self.tasks.blockSignals(False)

    def _fill_detail(self, view, detail):
        if not detail:
            self.detail.setPlainText(
                (view.get("message") or "")
                + "\n请先开启本机任务并选择房间；任务列表只来自只读的 task_offers / task_todo。"
            )
            self._set_consent(False, False)
            self.thread.setText("专用会话：未选择（同一线程一次只接一个任务）")
            return
        lines = [
            f"任务：{detail.get('title', '')} · 状态 {STATE_TEXT.get(detail.get('state'), detail.get('state') or '')} · v{detail.get('version', '')}",
            f"房间：{detail.get('roomId', '')} · 任务号 {detail.get('taskId', '')}",
            f"提出人：{detail.get('proposerUid', '')} · 受派人：{detail.get('ownerUid', '')} · 验收人：{detail.get('reviewerUid', '')}",
            f"来源：话题 {detail.get('topicId', '')} 第 {detail.get('sourceSeq', '')} 条 · 发布引用："
            + (detail.get("publicationRef") or "无")
            + "（不透明引用，不解析）",
            f"目标：{detail.get('objective', '')}",
            f"验收条件：{detail.get('acceptance', '')}",
            "依赖任务："
            + ("、".join(detail.get("dependsOn") or []) or "无")
            + "（精确输入成果版本以领取时服务端固定返回为准）",
            "精确输入版本（inputs，服务端固定）："
            + ("、".join(detail.get("inputs") or []) or "尚未领取")
            + (" · 已确认输入版本" if detail.get("inputsConfirmed") else " · 待本人确认输入版本"),
            f"同意：{'已勾选同意' if detail.get('consented') else '未同意（需本人逐任务勾选）'}",
            f"阶段：{detail.get('phase', '')} — {detail.get('phaseText', '')}",
            f"尝试：第 {detail.get('attemptNo', 0)} 次 · 尝试号 {detail.get('attemptId', '') or '—'}",
            (
                f"租约：剩余 {max(0, int(detail.get('leaseRemainingMs', 0) // 1000))} 秒"
                f"（截止 {_clock_text(detail.get('leaseUntilMs', 0))}）"
                f" · 心跳 30 秒 · 下次心跳 {_clock_text(detail.get('nextHeartbeatMs', 0))}"
            ),
        ]
        if detail.get("stopText"):
            lines.append("停止状态：" + detail["stopText"])
        if detail.get("blockedText") or detail.get("blockedReason"):
            lines.append("阻塞：" + (detail.get("blockedText") or detail.get("blockedReason", "")))
        if detail.get("reasonText") or detail.get("reasonCode"):
            lines.append("原因：" + (detail.get("reasonText") or detail.get("reasonCode", "")))
        if detail.get("hold"):
            lines.append("需本人确认继续：重启或核对后不会自动心跳/不重新执行，提交前请先点「继续心跳」")
        reasons = "、".join(detail.get("capabilityReasons") or []) or "无"
        lines.append(
            f"能力模式：{detail.get('capabilityMode', '')}（原因：{reasons}）"
            " · 本机手动路径：复制说明在专用会话手动操作；"
            "不自动执行、不自动审批、不上传工作目录"
        )
        review_mode = detail.get("reviewMode") or detail.get("capabilityMode", "")
        lines.append(
            f"本机预览：{detail.get('reviewState') or '未生成'} · 模式 {review_mode}"
        )
        events = [e for e in (detail.get("events") or []) if isinstance(e, dict)]
        if events:
            lines.append(
                "事件："
                + "；".join(
                    f"{_clock_text(e.get('at', 0))} {e.get('event', '')}"
                    + (f"（{e.get('code', '')}）" if e.get("code") else "")
                    for e in events[-4:]
                )
            )
        for risk in detail.get("riskLines") or view.get("riskLines") or []:
            lines.append("风险：" + str(risk))
        self.detail.setPlainText("\n".join(lines))
        self._set_consent(True, bool(detail.get("consented")))
        self._update_thread()

    def _update_thread(self):
        tid = self._thread_id()
        if tid:
            title = f"（{self.tid_title[:24]}）" if self.tid_title and tid == self.tid else ""
            self.thread.setText(f"专用会话：{_short(tid)}{title} · 同一线程一次只接一个任务")
        else:
            self.thread.setText(
                "专用会话：未选择（同一线程一次只接一个任务；讨论中的线程不能同时接执行任务）"
            )

    def _set_consent(self, enabled, checked):
        self.consent.setEnabled(bool(enabled))
        if self.consent.isChecked() != bool(checked):
            self.consent.blockSignals(True)
            try:
                self.consent.setChecked(bool(checked))
            finally:
                self.consent.blockSignals(False)

    def _fill_review(self, detail):
        state = detail.get("reviewState") or ""
        if not state:
            self.reviewinfo.setPlainText("本机预览：尚未生成。领取并确认输入版本后可生成（不发起任何执行或调用）。")
            self.reviewcopy.setPlainText("")
            return
        lines = [
            (
                f"预览状态：{state} · 模式：{detail.get('reviewMode') or detail.get('capabilityMode', '')}"
                f" · 能力：{detail.get('capabilityMode', '')}（dispatch 固定 none，invoked 固定 0）"
            ),
        ]
        notice = detail.get("reviewNotice") or ""
        if notice:
            lines.append(notice)
        for limit in detail.get("reviewLimits") or []:
            lines.append("限制：" + str(limit))
        self.reviewinfo.setPlainText("\n".join(lines))
        self.reviewcopy.setPlainText(detail.get("reviewCopy") or "")

    def _fill_outcome(self, view):
        outcome = view.get("outcome") if isinstance(view.get("outcome"), dict) else None
        extracted = view.get("extracted") if isinstance(view.get("extracted"), dict) else None
        if outcome is not None:
            sig = (
                outcome.get("savedAtMs"),
                outcome.get("kind"),
                outcome.get("ref"),
                outcome.get("commitSha"),
                outcome.get("summary"),
                outcome.get("verify"),
                outcome.get("limits"),
            )
            if sig != self.outcome_sig:
                self.outcome_sig = sig
                self._load_editor(outcome)
                self._clear_confirm()
        elif extracted is not None:
            esig = (extracted.get("summary"), tuple(extracted.get("artifacts") or []))
            if esig != self.extract_sig:
                self.extract_sig = esig
                self.outcome_sig = None
                self.summary.setText(extracted.get("summary") or "")
        else:
            self.extract_sig = None

    def _load_editor(self, values):
        self.filling = True
        try:
            kind = values.get("kind") or "text"
            index = self.kind.findData(kind)
            self.kind.setCurrentIndex(max(index, 0))
            self.ref.setText(values.get("ref") or "")
            self.sha.setText(values.get("commitSha") or "")
            self.summary.setText(values.get("summary") or "")
            self.verify.setText(values.get("verify") or "")
            self.limits.setText(values.get("limits") or "")
            self.sha.setEnabled(kind == "repo")
        finally:
            self.filling = False

    def _clear_confirm(self):
        self.filling = True
        try:
            self.confirm.setChecked(False)
        finally:
            self.filling = False

    def _update_hooks(self):
        view = self.view or {}
        group = self.group or {}
        bits = []
        if group.get("bound"):
            bits.append(f"群讨论：{group.get('label')} · {group.get('slot') or ''}（讨论中的会话不能同时接执行任务）")
        elif group.get("protocol") == "v2":
            count = len(view.get("groupRooms") or [])
            bits.append(f"可见讨论房间 {count} 个（讨论中的会话不能同时接执行任务）")
        if not view:
            bits.append("本机任务：等待茶室连接")
        else:
            if view.get("connected"):
                bits.append(f"设备 {view.get('device', '')} 已连接")
            else:
                bits.append("未连接星环茶室：不能领取或提交")
            if view.get("lost"):
                bits.append("设备授权已失效：已停心跳与新提交，保留记录待核对")
            if view.get("broken"):
                bits.append("面板已暂停：" + str(view.get("broken")))
            if view.get("protocolBlocked"):
                bits.append("服务协议不匹配或房间开关未开启：已停发该房间写操作")
            bits.append("只读轮询 " + ("开启" if view.get("watch") else "关闭"))
        self.hooks.setText(" · ".join(b for b in bits if b))

    def _show_status(self):
        view = self.view or {}
        parts = []
        if self.err:
            parts.append(self.err)
        if view.get("notice"):
            parts.append(str(view["notice"]))
        if view.get("message"):
            parts.append(str(view["message"]))
        if not parts:
            parts.append("本机任务默认关闭；开启并选择房间后只读显示任务列表")
        self.status.setText("\n".join(dict.fromkeys(parts)))

    def _update_outlook(self):
        detail = (self.view or {}).get("detail") or {}
        if not detail:
            self.outlook.setPlainText("")
            return
        kind = self.kind.currentData() or "text"
        ref = self.ref.text().strip()
        if kind == "text" and not ref:
            ref = self.summary.text().strip()
        lines = [
            "即将发出的协议字段（task_submit；仅本机预览，保存后需二次确认才发送）：",
            (
                f"taskId={detail.get('taskId', '')} · attemptId={detail.get('attemptId', '') or '—'}"
                f" · expectedVersion={detail.get('version', '')}"
            ),
            f"kind={kind} · ref={ref}",
        ]
        if kind == "repo":
            lines.append(f"commitSha={self.sha.text().strip()}")
        lines.append(f"summary={self.summary.text()}")
        lines.append(f"verify={self.verify.text()}")
        lines.append(f"limits={self.limits.text()}")
        lines.append("不含：本机路径、工作目录内容、会话/线程 ID、日志或未选成果引用")
        self.outlook.setPlainText("\n".join(lines))

    def _sync_buttons(self, *_args):
        view = self.view or {}
        actions = view.get("actions") or {}
        detail = view.get("detail") if isinstance(view.get("detail"), dict) else {}
        busy = bool(view.get("busy"))
        room_id = self.rooms.currentData() or view.get("room")
        enabled = bool(room_id) and self._room_enabled(room_id)
        self.rooms.setEnabled(bool(view.get("rooms")) and not busy)
        self.enable.setEnabled(bool(actions.get("can_enable")) and bool(room_id) and not busy)
        self.enable.setText("关闭本房任务" if enabled else "开启本机任务")
        self.refresh.setEnabled(bool(actions.get("can_refresh")) and not busy)
        self.pick.setEnabled(bool(view.get("connected")) and not busy)
        self.consent.setEnabled(
            (bool(actions.get("can_consent")) and not busy) or bool(detail.get("consented"))
        )
        tid = self._thread_id()
        self.claim.setEnabled(
            bool(actions.get("can_claim"))
            and bool(tid)
            and self.consent.isChecked()
            and not busy
        )
        self.inputs.setEnabled(bool(actions.get("can_confirm_inputs")) and not busy)
        self.startlocal.setEnabled(bool(actions.get("can_start_local")) and not busy)
        self.finishlocal.setEnabled(bool(actions.get("can_finish_local")) and not busy)
        self.prepare.setEnabled(bool(actions.get("can_prepare")) and not busy)
        previewing = detail.get("reviewState") == "preview"
        allow = bool(actions.get("can_approve_review")) and previewing and not busy
        self.approve.setEnabled(allow)
        self.reviewreject.setEnabled(allow)
        self.reviewcancel.setEnabled(allow)
        self.extract.setEnabled(bool(actions.get("can_select")) and not busy)
        self.save.setEnabled(bool(actions.get("can_save")) and not busy)
        self.drop.setEnabled(bool(actions.get("can_reject_preview")) and not busy)
        self.confirm.setEnabled(bool(view.get("outcome")) and not busy)
        self.submit.setEnabled(
            bool(actions.get("can_submit")) and self.confirm.isChecked() and not busy
        )
        self.reconcile.setEnabled(bool(actions.get("can_reconcile")) and not busy)
        self.release.setEnabled(bool(actions.get("can_release")) and not busy)
        self.continuebtn.setEnabled(bool(actions.get("can_continue")) and not busy)
        self.abandon.setEnabled(bool(actions.get("can_abandon")) and not busy)
