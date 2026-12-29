from __future__ import annotations

import textwrap
import time

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QSpinBox,
    QWidget,
)

from .common import Problem, validation
from .mail import KEY_RX, origin
from .team import DEFAULT_ROLES, STARTERS, alias_text, confirm_count, extract_invite
from .visual import GRAY, INK, PINE, RUST, Seat, box, btn, font, ico, label, panel, row, scroll
from .wire import decode_invite


def field(hint="", value="", maxlen=120):
    w = QLineEdit()
    w.setPlaceholderText(hint)
    w.setMaxLength(maxlen)
    w.setText(value)
    w.setFont(font(14, 400))
    w.setMinimumHeight(38)
    w.setMinimumWidth(10)
    return w


def explain(parent, title, text):
    dlg = QMessageBox(parent)
    dlg.setWindowTitle(title)
    dlg.setTextFormat(Qt.TextFormat.PlainText)
    dlg.setText(text)
    dlg.addButton("知道了", QMessageBox.ButtonRole.AcceptRole)
    dlg.exec()


def confirm(parent, title, text, allow="确定"):
    dlg = QMessageBox(parent)
    dlg.setWindowTitle(title)
    dlg.setTextFormat(Qt.TextFormat.PlainText)
    dlg.setText(text)
    yes = dlg.addButton(allow, QMessageBox.ButtonRole.AcceptRole)
    no = dlg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    dlg.setDefaultButton(no)
    dlg.exec()
    return dlg.clickedButton() == yes


class Method(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        ico("down", PINE).paint(p, self.width() - 25, int((self.height() - 17) / 2), 17, 17)
        p.end()

    def wheelEvent(self, event):
        event.ignore()


class Number(QSpinBox):
    def __init__(self, low, high, value):
        super().__init__()
        self.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setRange(low, high)
        self.setValue(value)
        self.setFixedHeight(35)
        self.setMinimumWidth(44)
        self.setMaximumWidth(80)

    def group(self, width):
        controls = QWidget()
        line = row(controls, gap=3)
        self.setFixedWidth(width)
        for i in range(3):
            if i == 1:
                line.addWidget(self)
            else:
                b = btn("−" if i == 0 else "+", self.stepDown if i == 0 else self.stepUp, h=34)
                b.setFont(font(18, 500))
                b.setFixedWidth(30)
                b.setObjectName("nudge")
                b.setAccessibleName(
                    ("减少" if i == 0 else "增加") + ("发言间隔" if width > 50 else "讨论轮数")
                )
                b.setAutoRepeat(True)
                line.addWidget(b)
        return controls

    def wheelEvent(self, event):
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


class Picker(QDialog):
    def __init__(self, parent, service, side, exclude=""):
        super().__init__(parent)
        self.service = service
        self.exclude = exclude
        self.result_row = None
        self.rev = 0
        self.cursor = None
        self.excluded = 0
        self.setWindowTitle("选择 Codex 会话 " + side)
        self.resize(555, 555)
        self.setMinimumSize(410, 375)
        l = box(self, pad=24, gap=12)
        l.addWidget(label("选择会话 " + side, 22, INK, 700))
        l.addWidget(
            label("只列出当前账号未归档的原始桌面会话。请优先选择专用会话。", 13, GRAY, 400, True)
        )
        self.search = field("搜索会话标题，或粘贴完整会话 UUID")
        self.search.addAction(ico("search", GRAY), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        l.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("picker")
        self.list.setFont(font(14, 400))
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setSpacing(1)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        l.addWidget(self.list, 1)
        foot = row()
        self.state = label("", 12, GRAY, 400, True)
        foot.addWidget(self.state, 1)
        self.more = btn("加载更多", lambda: self.fetch(True), "link", h=30)
        foot.addWidget(self.more)
        l.addLayout(foot)
        controls = row()
        self.refresh = btn("刷新", self.fetch, "link")
        controls.addWidget(self.refresh)
        controls.addStretch()
        controls.addWidget(btn("取消", self.reject))
        self.ok = btn("使用此会话", self.choose, "primary")
        controls.addWidget(self.ok)
        l.addLayout(controls)
        self.ok.setEnabled(False)
        self.timer = QTimer(self)
        self.timer.setInterval(300)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fetch)
        self.search.textChanged.connect(self.filter)
        self.list.currentItemChanged.connect(lambda now, old: self.ok.setEnabled(bool(now)))
        self.list.itemDoubleClicked.connect(lambda item: self.choose())
        self.search.returnPressed.connect(self.search_enter)
        self.fetch()

    def search_enter(self):
        if self.list.currentItem() and self.ok.isEnabled():
            self.choose()
        else:
            self.timer.stop()
            self.fetch()

    def filter(self):
        self.rev += 1
        self.list.clear()
        self.more.hide()
        self.state.setText("正在查找…")
        self.timer.start()

    def fetch(self, more=False):
        self.rev += 1
        ref = self.rev
        if not more:
            self.excluded = 0
            self.list.clear()
        self.state.setText("正在读取本机列表…")
        self.refresh.setEnabled(False)
        self.more.hide()

        def update(data, error):
            if ref != self.rev:
                return
            self.refresh.setEnabled(True)
            if error:
                self.state.setText(error)
                return
            self.cursor = data["cursor"]
            self.excluded += data.get("excluded", 0)
            self.more.setVisible(bool(self.cursor))
            seen = {
                self.list.item(j).data(Qt.ItemDataRole.UserRole)["id"] for j in range(self.list.count())
            }
            for t in data["rows"]:
                if t["id"] == self.exclude or t["id"] in seen:
                    continue
                when = time.strftime("%m-%d %H:%M", time.localtime(t.get("updated") or 0))
                item = QListWidgetItem(t["title"] + "\n" + when + "    ·    " + t["id"][-12:])
                seen.add(t["id"])
                item.setToolTip(t["id"])
                item.setData(Qt.ItemDataRole.UserRole, t)
                self.list.addItem(item)
            if self.list.count() == 1 and self.search.text().strip() and not self.cursor:
                self.list.setCurrentRow(0)
            note = f"  ·  已隐藏 {self.excluded} 条占用的会话" if self.excluded else ""
            self.state.setText(
                (
                    f"共 {self.list.count()} 条可选"
                    if self.list.count()
                    else "没有可选会话。可先在 Codex 完成首轮对话，再刷新。"
                )
                + note
            )

        self.service.ask(
            "threads", update, search=self.search.text(), cursor=self.cursor if more else None
        )

    def choose(self):
        it = self.list.currentItem()
        if not it:
            return
        self.result_row = it.data(Qt.ItemDataRole.UserRole)
        self.rev += 1
        self.accept()

    def done(self, result):
        self.timer.stop()
        self.rev += 1
        super().done(result)


LOCAL, HOST, GUEST = range(3)


class Compose(QWidget):
    created = Signal(str)
    modeChanged = Signal(int)

    def __init__(self, service):
        super().__init__()
        self.service = service
        self.mode = HOST
        self.busy = False
        self.spec = None
        self.drafts = {}
        self.saved = {}
        self.role_labels = {}
        self.setObjectName("page")
        outer = box(self)
        self.body = QWidget()
        self.area = scroll(self.body)
        outer.addWidget(self.area, 1)
        layout = box(self.body, pad=(28, 21, 28, 16), gap=14)
        self.layout_main = layout

        head = row(gap=8)
        self.heading = label("邀请同事", 25, INK, 700)
        head.addWidget(self.heading)
        head.addStretch()
        self.steps = label("", 13, PINE, 600)
        head.addWidget(self.steps)
        layout.addLayout(head)

        self.lead = label("", 14, GRAY, 400, True)
        layout.addWidget(self.lead)

        self.joinBox = panel()
        j = box(self.joinBox, pad=16, gap=10)
        j.addWidget(label("同事发来的邀请", 16, INK, 600))
        self.token = field("粘贴整段邀请或 XHD1- 开头的邀请码", maxlen=4097)
        self.token.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.token.setClearButtonEnabled(True)
        self.token.setAccessibleName("同事发来的邀请")
        j.addWidget(self.token)
        self.site = label("", 13, GRAY, 400, True)
        self.site.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        j.addWidget(self.site)
        layout.addWidget(self.joinBox)

        self.topicBox = panel()
        ml = box(self.topicBox, pad=(16, 12, 16, 13), gap=9)
        title = row(gap=6)
        title.addWidget(label("讨论话题", 16, INK, 600))
        title.addStretch()
        self.presets = []
        for t in STARTERS[:3]:
            b = btn(t.title, lambda t=t: self.apply_starter(t), "chip", h=30)
            b.setToolTip(t.first + "\n" + t.second + "\n" + t.topic)
            self.presets.append(b)
            title.addWidget(b)
        self.more = btn("更多场景", self.more_topics, "chip", "down", h=30)
        self.more.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        title.addWidget(self.more)
        ml.addLayout(title)
        self.topic = QPlainTextEdit()
        self.topic.setPlaceholderText(
            "写下希望同事一起解决的问题，或点上方场景填入示例和分工。\n只填写适合发给对方的内容。"
        )
        self.topic.setAccessibleName("讨论话题")
        self.topic.setFixedHeight(82)
        self.topic.setFont(font(15, 400))
        self.topic.setTabChangesFocus(True)
        self.topic.textChanged.connect(self.changed_topic)
        ml.addWidget(self.topic)
        layout.addWidget(self.topicBox)

        self.previewPanel = panel("hint")
        pl = box(self.previewPanel, pad=14, gap=7)
        preview_header = row()
        preview_header.addWidget(label("邀请内容", 16, PINE, 600))
        preview_header.addStretch()
        self.replace_invite = btn("更换邀请或位置", self.replace_preview, "link", h=28)
        preview_header.addWidget(self.replace_invite)
        pl.addLayout(preview_header)
        self.previewText = QPlainTextEdit()
        self.previewText.setReadOnly(True)
        self.previewText.setFont(font(14))
        self.previewText.setAccessibleName("收到的邀请内容")
        self.previewText.setFixedHeight(150)
        self.previewText.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.previewText.setStyleSheet(
            "QPlainTextEdit{border:0;background:transparent;color:#182F2A;padding:0;}"
        )
        self.previewText.setTabChangesFocus(True)
        pl.addWidget(self.previewText)
        layout.addWidget(self.previewPanel)

        self.people = QWidget()
        seats = row(self.people, gap=12)
        self.seats = {}
        self.roles = {}
        self.columns = {}
        self.role_box = QWidget()
        role_bar = row(self.role_box, gap=9)
        self.swap = btn("", self.swap_roles, "plain", "swap", h=36)
        self.swap.setFixedWidth(39)
        self.swap.setAccessibleName("交换双方分工")
        self.swap.setToolTip("交换双方分工，保留已选会话")
        self.swap.setStyleSheet("padding:1px;")
        for i, side in enumerate("AB"):
            col = QWidget()
            self.columns[side] = col
            sl = box(col, gap=7)
            seat = Seat(side)
            seat.clicked.connect(lambda checked=False, s=side: self.choose(s))
            self.seats[side] = seat
            sl.addWidget(seat)
            role = field("填写分工", DEFAULT_ROLES[i], 80)
            role.setAccessibleName("会话 " + side + " 的分工")
            role.setToolTip("可编辑分工。对方可在预览时看到。")
            self.roles[side] = role
            role_row = row(gap=7)
            self.role_labels[side] = label("", 13, GRAY, 500)
            role_row.addWidget(self.role_labels[side])
            role_row.addWidget(role, 1)
            role_bar.addLayout(role_row, 1)
            if i == 0:
                role_bar.addWidget(self.swap)
            seats.addWidget(col, 1)
        self.peerBox = panel("peer")
        peer_row = row(self.peerBox, pad=(13, 6, 10, 6), gap=12)
        self.peer_badge = label("B", 18, INK, 700)
        self.peer_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.peer_badge.setFixedSize(40, 40)
        peer_row.addWidget(self.peer_badge)
        pp = box(gap=1)
        peer_row.addLayout(pp, 1)
        self.peer_caption = label("", 14, INK, 600)
        self.alias = field("备注称呼，仅自己可见", maxlen=20)
        self.alias.setAccessibleName("同事的本机备注")
        self.alias.setObjectName("alias")
        self.alias.setMinimumHeight(26)
        self.alias.setClearButtonEnabled(True)
        pp.addWidget(self.peer_caption)
        pp.addWidget(self.alias)
        self.peerBox.setFixedHeight(66)
        self.columns["B"].layout().insertWidget(0, self.peerBox)
        layout.addWidget(self.people)
        layout.addWidget(self.role_box)

        self.transportBox = panel()
        tl = box(self.transportBox, pad=(16, 11, 16, 11), gap=7)
        bar = row(gap=8)
        self.method = Method()
        self.method.setAccessibleName("连接方式")
        self.method.addItems(["公司共享目录", "内网中转服务"])
        self.method.setFixedWidth(148)
        self.method.setMinimumHeight(38)
        bar.addWidget(self.method)
        self.folder = field("选双方都能读写的共享目录", maxlen=1000)
        self.folder.setAccessibleName("共享目录")
        self.browseBtn = btn("浏览", self.browse, "plain", "folder", h=38)
        bar.addWidget(self.folder, 1)
        bar.addWidget(self.browseBtn)
        self.url = field("公司提供的 HTTPS 中转地址", maxlen=320)
        self.url.setAccessibleName("中转地址")
        bar.addWidget(self.url, 1)
        tl.addLayout(bar)
        self.creator = field("粘贴管理员提供的创建凭证。仅发起人需要，不会保存。", maxlen=65)
        self.creator.setAccessibleName("中转创建凭证")
        self.creator.setEchoMode(QLineEdit.EchoMode.Password)
        tl.addWidget(self.creator)
        last = row(gap=6)
        self.desc = label("", 12, GRAY, 400, True)
        last.addWidget(self.desc, 1)
        self.pin = btn("记住位置", self.remember, "link", h=25)
        self.pin.setFont(font(12, 600))
        last.addWidget(self.pin)
        tl.addLayout(last)
        layout.addWidget(self.transportBox)

        self.options = panel("hint")
        opts = box(self.options, pad=(15, 10, 15, 10), gap=7)
        bottom = row(gap=8)
        self.schedule = QWidget()
        sched = row(self.schedule, gap=8)
        sched.addWidget(label("轮数", 13, INK))
        self.rounds = Number(1, 50, 2)
        self.rounds.setAccessibleName("每人发言次数")
        self.rounds.setToolTip("双方各发言一次算一轮")
        sched.addWidget(self.rounds.group(44))
        sched.addSpacing(8)
        sched.addWidget(label("间隔", 13, INK))
        self.gap = Number(0, 3600, 2)
        self.gap.setAccessibleName("发言间隔秒数")
        sched.addWidget(self.gap.group(74))
        self.gap.setSuffix(" 秒")
        bottom.addWidget(self.schedule)
        bottom.addStretch()
        self.auto = QCheckBox("自动收发")
        self.auto.setCursor(Qt.CursorShape.PointingHandCursor)
        self.auto.setFont(font(14, 600))
        bottom.addWidget(self.auto)
        opts.addLayout(bottom)
        self.policy = label("", 13, "#35594E", 400, True)
        opts.addWidget(self.policy)
        layout.addWidget(self.options)
        self.joinHelp = panel("hint")
        info = box(self.joinHelp, pad=16, gap=8)
        info.addWidget(label("加入前请确认", 15, PINE, 600))
        info.addWidget(
            label(
                "邀请来自认识的同事，连接地址属于公司。预览不会发言。加入后，请通过你们平时联系的渠道回传 6 位核对码。",
                14,
                INK,
                400,
                True,
            )
        )
        layout.addWidget(self.joinHelp)
        layout.addStretch(1)

        self.footer = panel("foot")
        self.fr = row(self.footer, pad=(28, 12, 28, 13), gap=9)
        footer_text = box(gap=5)
        self.consent = QCheckBox("允许所选会话参加这次同事讨论")
        self.consent.setFont(font(14, 600))
        self.consent.setCursor(Qt.CursorShape.PointingHandCursor)
        footer_text.addWidget(self.consent, 0, Qt.AlignmentFlag.AlignLeft)
        self.hint = label("", 12, GRAY, 400, True)
        footer_text.addWidget(self.hint)
        self.fr.addLayout(footer_text, 1)
        self.submit = btn("生成邀请", self.go, "primary", "arrow", h=44)
        self.submit.setMinimumWidth(138)
        self.fr.addWidget(self.submit)
        outer.addWidget(self.footer)
        self.token.textChanged.connect(self.edit_token)
        self.method.currentIndexChanged.connect(self.change_method)
        self.folder.textChanged.connect(self.address_changed)
        self.url.textChanged.connect(self.url_changed)
        self.creator.textChanged.connect(self.material_changed)
        self.alias.textChanged.connect(self.material_changed)
        for w in self.roles.values():
            w.textChanged.connect(self.material_changed)
        self.auto.toggled.connect(self.material_changed)
        self.rounds.valueChanged.connect(self.material_changed)
        self.gap.valueChanged.connect(self.material_changed)
        self.consent.toggled.connect(self.summary)
        self.set_mode(HOST, force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = self.width() < 730 or self.height() < 690
        pad = 16 if compact else 28
        self.layout_main.setContentsMargins(pad, 12 if compact else 21, pad, 12)
        self.layout_main.setSpacing(9 if compact else 14)
        self.fr.setContentsMargins(pad, 11, pad, 11)
        self.topic.setFixedHeight(74 if compact else 99)
        self.lead.setVisible(not compact)

    def more_topics(self):
        menu = QMenu(self)
        for starter in STARTERS[3:]:
            action = menu.addAction(
                starter.title
                + "    "
                + starter.first.split(" · ")[0]
                + " × "
                + starter.second.split(" · ")[0]
            )
            action.triggered.connect(lambda checked=False, t=starter: self.apply_starter(t))
        menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        menu.deleteLater()

    def apply_starter(self, starter):
        if self.busy or self.mode == GUEST:
            return
        roles = [f.text() for f in self.roles.values()]
        text = self.topic.toPlainText()
        preset = any(s.topic == text and s.roles == roles for s in STARTERS)
        if (
            (text.strip() or roles != list(DEFAULT_ROLES))
            and not preset
            and not confirm(
                self,
                "替换话题和分工",
                "当前内容已修改。改用示例会替换话题与两方分工，已选会话保留。",
                "使用示例",
            )
        ):
            return
        self.topic.setPlainText(starter.topic)
        for i, role in enumerate(self.roles.values()):
            role.setText(starter.roles[i])
            role.setCursorPosition(0)
        self.topic.setFocus()
        self.topic.moveCursor(QTextCursor.MoveOperation.End)

    def swap_roles(self):
        first, second = self.roles["A"], self.roles["B"]
        a, b = first.text(), second.text()
        first.setText(b)
        second.setText(a)
        first.setCursorPosition(0)
        second.setCursorPosition(0)
        self.material_changed()

    def changed_topic(self):
        if hasattr(self, "consent"):
            self.material_changed()

    def material_changed(self):
        self.consent.setChecked(False)
        self.summary()

    def error(self, msg, widget=None):
        self.hint.setStyleSheet("color:" + RUST)
        self.hint.setText(msg)
        if widget is not None:
            if widget is not self.consent:
                self.area.ensureWidgetVisible(widget, 0, 14)
            widget.setFocus()

    def busy_set(self, value):
        self.busy = value
        self.body.setEnabled(not value)
        self.submit.setEnabled(not value)
        self.consent.setEnabled(not value)
        if value:
            self.submit.setText("正在核对…")
        else:
            self.summary()

    def browse(self):
        location = QFileDialog.getExistingDirectory(self, "选择可共同读写的公司共享目录")
        if location:
            self.folder.setText(location)

    def location(self):
        if self.mode != GUEST and self.method.currentIndex() == 1:
            return {"mode": "server", "location": self.url.text().strip()}
        return {"mode": "folder", "location": self.folder.text().strip()}

    def update_pin(self):
        saved = self.location() == self.saved
        self.pin.setText("忘记位置" if saved else "记住位置")
        self.pin.setToolTip("仅在本机记住一个位置。替换时覆盖原位置，创建凭证和邀请码不会保存。")

    def load_saved(self):
        def complete(item, err):
            if err:
                self.error("无法读取常用位置，仍可手动填写")
                return
            self.saved = item
            if (
                item
                and not self.busy
                and self.mode == HOST
                and not self.folder.text()
                and not self.url.text()
                and not self.creator.text()
            ):
                self.set_address(item)
            self.update_pin()

        self.service.ask("connection", complete)

    def set_address(self, item):
        self.method.setCurrentIndex(int(item.get("mode") == "server"))
        if item.get("mode") == "folder":
            self.folder.setText(item["location"])
        elif item.get("mode") == "server":
            self.url.setText(item["location"])

    def remember(self):
        value = self.location()
        if value == self.saved:
            value = {}
        elif self.saved and not confirm(
            self,
            "替换常用位置",
            "仅在本机记住一个公司共享目录或中转地址。是否替换已记住的位置？",
            "替换",
        ):
            return
        if value and not value["location"]:
            self.error("请先填写要记住的位置", self.folder if value["mode"] == "folder" else self.url)
            return
        self.pin.setEnabled(False)

        def done(result, error):
            self.pin.setEnabled(True)
            if error:
                self.error(error)
                return
            self.saved = result
            self.update_pin()
            self.hint.setText(
                "已在本机记住位置，未保存任何凭证" if result else "已清除记住的位置，当前输入保留"
            )

        self.service.ask("connection", done, value=value)

    def url_changed(self):
        self.creator.clear()
        self.address_changed()

    def address_changed(self):
        self.update_pin()
        self.material_changed()
        if self.mode == GUEST:
            self.invalidate()

    def edit_token(self):
        if self.mode != GUEST:
            return
        self.invalidate()
        self.alias.clear()
        try:
            obj = decode_invite(extract_invite(self.token.text()))
        except Problem as exc:
            self.site.setText(
                str(exc) if self.token.text().strip() else "粘贴后先核对连接位置，再点击预览。"
            )
            self.transportBox.hide()
            return
        remote = obj["mode"] == "server"
        self.transportBox.setVisible(not remote)
        self.site.setText(
            "预览将访问以下地址，请核对它属于公司。\n"
            + "\n".join(textwrap.wrap(obj["site"], 55, break_on_hyphens=False))
            if remote
            else "对方使用共享目录。请核对位置，两台电脑的盘符可以不同。"
        )
        self.change_method()

    def replace_preview(self):
        self.edit_token()
        self.token.setFocus()
        self.token.selectAll()
        self.area.verticalScrollBar().setValue(0)

    def invalidate(self):
        self.joinBox.show()
        self.spec = None
        self.consent.setChecked(False)
        self.seats["B"].clear()
        self.auto.setChecked(False)
        self.options.hide()
        self.people.hide()
        self.consent.hide()
        self.previewPanel.hide()
        self.previewText.clear()
        self.joinHelp.show()
        self.summary()

    def set_mode(self, index, force=False):
        if self.busy:
            return
        if not force and self.mode == index:
            self.modeChanged.emit(index)
            return
        if not force and self.mode != GUEST:
            self.drafts[self.mode] = {
                "topic": self.topic.toPlainText(),
                "roles": [field.text() for field in self.roles.values()],
                "seats": {k: v.choice for k, v in self.seats.items()},
                "rounds": self.rounds.value(),
                "gap": self.gap.value(),
                "alias": self.alias.text(),
            }
        self.mode = index
        self.spec = None
        self.previewText.clear()
        self.creator.clear()
        self.token.clear()
        data = self.drafts.get(index, {})
        self.topic.setPlainText(data.get("topic", ""))
        self.alias.setText(data.get("alias", ""))
        self.gap.setValue(data.get("gap", 2))
        self.rounds.setValue(data.get("rounds", 3 if index == LOCAL else 2))
        self.heading.setText(["本机互聊", "邀请同事", "加入对话"][index])
        self.lead.setText(
            [
                "选择两条空闲的已有会话，A 先发言。",
                "你和同事各选一条已有会话，两个 Codex 围绕同一话题轮流发言。",
                "先核对话题和分工，再决定是否让自己的 Codex 参与。",
            ][index]
        )
        self.peer_badge.setText("A" if index == GUEST else "B")
        self.peer_badge.setStyleSheet(
            "border-radius:14px;color:#12624E;background:#DBEFE6"
            if index == GUEST
            else "border-radius:14px;color:#A95729;background:#F8E6D8"
        )
        self.steps.setText(
            [
                "同一台电脑  ·  两条已有会话",
                "1  生成邀请    ›    2  核对身份    ›    3  开始讨论",
                "1  预览邀请    ›    2  选择会话    ›    3  回传核对码",
            ][index]
        )
        self.joinBox.setVisible(index == GUEST)
        self.joinHelp.setVisible(index == GUEST)
        self.transportBox.setVisible(index == HOST)
        self.method.setVisible(index == HOST)
        self.topicBox.setVisible(index != GUEST)
        self.previewPanel.hide()
        self.people.setVisible(index != GUEST)
        self.role_box.setVisible(index != GUEST)
        self.options.setVisible(index != GUEST)
        self.schedule.setVisible(index != GUEST)
        self.columns["A" if index == GUEST else "B"].layout().insertWidget(0, self.peerBox)
        self.peerBox.setVisible(index != LOCAL)
        self.peer_caption.setText(
            "发起同事 · 对方已选好会话" if index == GUEST else "受邀同事 · 由对方自己选会话"
        )
        for i, side in enumerate("AB"):
            self.role_labels[side].setText(
                (side + " 分工") if index == LOCAL else ("我的分工" if side == "A" else "同事分工")
            )
            self.role_labels[side].setVisible(index != GUEST)
            self.roles[side].setVisible(index != GUEST)
            self.roles[side].setText(data.get("roles", DEFAULT_ROLES)[i])
            self.roles[side].setCursorPosition(0)
            self.seats[side].setVisible(index == LOCAL or side == ("A" if index == HOST else "B"))
            self.seats[side].team = index != LOCAL
            self.seats[side].choose(data.get("seats", {}).get(side))
        self.auto.setText("自动转发" if index == LOCAL else "本机自动收发")
        self.auto.setChecked(index == LOCAL)
        self.consent.setChecked(False)
        self.consent.setVisible(index == HOST)
        if self.saved and index != LOCAL:
            self.set_address(self.saved)
        self.change_method()
        if index == GUEST:
            self.edit_token()
        self.summary()
        self.area.verticalScrollBar().setValue(0)
        self.modeChanged.emit(index)

    def change_method(self):
        folder = self.method.currentIndex() == 0 or self.mode == GUEST
        self.folder.setVisible(folder)
        self.browseBtn.setVisible(folder)
        self.url.setVisible(not folder)
        self.creator.setVisible(not folder)
        if folder:
            self.creator.clear()
        self.desc.setText(
            "双方需访问同一目录，位置另行告知。没有共享盘可选内网中转。"
            if folder and self.mode != GUEST
            else "只选择双方实际共享的目录，不能使用各自的网盘副本。"
            if folder
            else "只用公司批准的中转。可记住地址，创建凭证每次单独填写。"
        )
        self.update_pin()
        self.material_changed()

    def summary(self):
        n = self.spec["limit"] if self.mode == GUEST and self.spec else self.rounds.value() * 2
        self.hint.setStyleSheet("color:" + GRAY)
        if self.mode == GUEST and not self.spec:
            self.hint.setText("只读取邀请内容，不会向 Codex 发送消息。")
        else:
            count = len(self.topic.toPlainText())
            text = f"双方各发言 {n // 2} 次，共 {n} 条。"
            if self.mode != LOCAL:
                checks = confirm_count(n, self.mode == HOST, self.auto.isChecked())
                effort = f"配对后预计需确认 {checks} 次" if checks else "配对后本机自动收发"
                text = f"本机最多回复 {n // 2} 次，{effort}。"
            if self.mode != GUEST and (n - 1) * self.gap.value() >= 86400:
                text = "总间隔达到 24 小时，请减少轮数或间隔。"
            if self.mode != GUEST and count >= 650:
                text += f"    话题 {count} / 800 字"
            self.hint.setText(text)
        if self.mode == LOCAL:
            policy = "每轮双方各说一次。只转发本次回复，请选无敏感资料的专用会话。"
        elif self.auto.isChecked():
            policy = (
                "对方发言直接进入所选会话，回复自动发给对方。双方均开启才会全自动。请用低权限专用会话。"
            )
        else:
            policy = "收到后先检查，发出前可编辑。模型能读到原对话，请选无敏感资料的专用会话。"
        self.policy.setText(policy)
        if not self.busy:
            self.submit.setText(
                ["开始对话", "生成邀请", "申请加入" if self.spec else "预览邀请"][self.mode]
            )

    def choose(self, side):
        other = self.seats["A" if side == "B" else "B"].choice if self.mode == LOCAL else None
        pick = Picker(self, self.service, side, other["id"] if other else "")
        if pick.exec() == QDialog.DialogCode.Accepted:
            self.seats[side].choose(pick.result_row)
            self.material_changed()
        pick.deleteLater()

    def reset(self):
        self.drafts.pop(self.mode, None)
        self.creator.clear()
        self.token.clear()
        self.folder.clear()
        self.url.clear()
        self.method.setCurrentIndex(0)
        self.set_mode(HOST, force=True)

    def go(self):
        if self.busy:
            return
        focus = self.token
        try:
            if self.mode == GUEST:
                token = extract_invite(self.token.text())
                obj = decode_invite(token)
                loc = obj["site"] or self.folder.text().strip()
                if not loc:
                    self.error("先选择与邀请人约定的共享目录", self.folder)
                    return
                if not self.spec:
                    self.busy_set(True)
                    self.service.ask("preview", self.got_preview, token=token, location=loc)
                    return
            else:
                focus = self.topic
                limit = self.rounds.value() * 2
                gap = self.gap.value()
                if (limit - 1) * gap >= 86400:
                    self.error("总间隔达到 24 小时，请减少轮数或间隔", self.gap)
                    return
                if not self.topic.toPlainText().strip():
                    self.error("请填写话题，也可以点击上方场景直接填入示例", self.topic)
                    return
                for side, w in self.roles.items():
                    if not w.text().strip():
                        self.error("请填写双方的分工", w)
                        return
                topic, roles = validation(
                    self.topic.toPlainText(), [w.text() for w in self.roles.values()], limit, gap
                )
            which = ["AB", "A", "B"][self.mode]
            ids = {}
            for side in which:
                item = self.seats[side].choice
                if not item:
                    self.error(
                        "请选择自己的 Codex 会话" if self.mode else "请选择会话 " + side,
                        self.seats[side],
                    )
                    return
                ids[side] = item["id"]
            if self.mode == GUEST:
                args = {"tid": ids["B"], "invite": token, "location": loc, "expected": self.spec}
            else:
                args = {"topic": topic, "roles": roles, "limit": limit, "gap": gap}
                if self.mode == LOCAL:
                    args.update(a=ids["A"], b=ids["B"])
                else:
                    x = self.location()
                    if x["mode"] == "folder":
                        if not x["location"]:
                            self.error("请选择双方都能读写的公司共享目录", self.folder)
                            return
                    else:
                        focus = self.url
                        origin(x["location"])
                        x["access"] = self.creator.text().strip()
                        if not KEY_RX.fullmatch(x["access"]):
                            self.error("请填写管理员提供的有效创建凭证", self.creator)
                            return
                    args.update(tid=ids["A"], transport=x)
            if self.mode != LOCAL:
                focus = self.alias
                args["alias"] = alias_text(self.alias.text().strip())
                if not self.consent.isChecked():
                    self.error("请核对话题、会话与收发方式，再勾选本次授权", self.consent)
                    return
            args["auto"] = self.auto.isChecked()
        except Problem as exc:
            self.error(str(exc), focus)
            return
        self.busy_set(True)
        self.service.ask(["local", "host", "guest"][self.mode], self.created_result, **args)

    def created_result(self, rid, error):
        self.busy_set(False)
        if error:
            self.error(error)
            return
        self.reset()
        self.created.emit(rid)

    def got_preview(self, spec, error):
        self.busy_set(False)
        if error:
            self.error(error)
            return
        self.spec = spec
        obj = decode_invite(extract_invite(self.token.text()))
        where = (
            ("公司中转   " + obj["site"])
            if obj["mode"] == "server"
            else ("共享目录   " + self.folder.text().strip())
        )
        self.joinBox.hide()
        self.transportBox.hide()
        self.previewText.setPlainText(
            f"{spec['topic']}\n\n对方分工   {spec['roles'][0]}\n我的分工   {spec['roles'][1]}\n"
            f"共 {spec['limit'] // 2} 轮，每条间隔至少 {spec['gap']} 秒，至 {time.strftime('%m-%d %H:%M', time.localtime(spec['expires']))}。\n{where}"
        )
        self.options.show()
        self.people.show()
        self.previewPanel.show()
        self.previewText.moveCursor(QTextCursor.MoveOperation.Start)
        self.area.verticalScrollBar().setValue(0)
        self.consent.show()
        self.joinHelp.hide()
        self.summary()
        QTimer.singleShot(
            40, lambda: self.area.ensureWidgetVisible(self.seats["B"], 0, 20) if self.spec else None
        )
