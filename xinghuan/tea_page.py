"""The default collaboration flow. All connection and conversation work runs on Service."""

from __future__ import annotations

import time

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPlainTextEdit,
    QSizePolicy,
    QWidget,
)

from .common import Problem, validation
from .compose import Method, Number, Picker, confirm, field
from .group_page import GroupPage
from .tea import SITE, name
from .team import DEFAULT_ROLES, STARTERS
from .visual import GRAY, INK, PINE, RUST, Seat, box, btn, font, ico, label, panel, row, scroll

TEA, INBOX = 3, 4


class People(QDialog):
    def __init__(self, parent, service):
        super().__init__(parent)
        self.service = service
        self.setWindowTitle("选择同事 · 星环茶室")
        self.resize(538, 526)
        self.entry = None
        self.rev = 0
        layout = box(self, pad=23, gap=12)
        layout.addWidget(label("选择同事", 22, INK, 700))
        self.search = field("搜索姓名或部门", maxlen=80)
        self.search.addAction(ico("search", GRAY), QLineEdit.LeadingPosition)
        self.search.setClearButtonEnabled(True)
        layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setObjectName("picker")
        self.list.setFont(font(14))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        layout.addWidget(self.list, 1)
        self.hint = label("", 13, GRAY, 400, True)
        layout.addWidget(self.hint)
        controls = row()
        controls.addWidget(btn("刷新", self.find, "link"))
        controls.addStretch()
        controls.addWidget(btn("取消", self.reject))
        self.ok = btn("选择同事", self.choose, "primary")
        self.ok.setEnabled(False)
        controls.addWidget(self.ok)
        layout.addLayout(controls)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.find)
        self.search.textChanged.connect(self.change)
        self.list.currentRowChanged.connect(lambda i: self.ok.setEnabled(i >= 0))
        self.list.itemDoubleClicked.connect(self.choose)
        self.find()

    def change(self):
        self.rev += 1
        self.list.clear()
        self.timer.start(260)

    def find(self):
        self.rev += 1
        request = self.rev
        self.list.clear()
        self.hint.setText("正在查询员工目录…")

        def show(data, err):
            if self.rev != request:
                return
            if err:
                self.hint.setText(err)
                return
            for p in data["people"]:
                status = "在线" if p["online"] else "已连接" if p["enrolled"] else "待首次连接"
                title = name(p) + "     ·     " + status + "     #" + p["id"][-6:]
                item = QListWidgetItem(title)
                item.setToolTip(title)
                item.setSizeHint(QSize(0, 43))
                item.setData(Qt.UserRole, p)
                self.list.addItem(item)
            self.hint.setText(
                "结果较多，请输入更完整的姓名或部门。"
                if data["more"]
                else "同名请核对标识。找不到同事时，请对方先连接星环对话。"
                if self.list.count()
                else "未找到同事？请对方先用员工账号连接星环对话，再按姓名搜索。"
            )

        self.service.ask("tea_roster", show, q=self.search.text().strip())

    def choose(self):
        item = self.list.currentItem()
        if item:
            self.entry = item.data(Qt.UserRole)
            self.accept()

    def done(self, result):
        self.timer.stop()
        self.rev += 1
        super().done(result)


def clip(s, n=48):
    s = " ".join(s.split())
    return s[:n] + "…" if len(s) > n else s


class TeaPage(QWidget):
    created = Signal(str)

    def __init__(self, service, legacy):
        super().__init__()
        self.service = service
        self.legacy = legacy
        self.mode = TEA
        self.busy = False
        self.connected = False
        self.device = ""
        self.recipient = None
        self.items = []
        self.setObjectName("page")
        outer = box(self)
        content = QWidget()
        self.area = scroll(content)
        outer.addWidget(self.area, 1)
        base = box(content, pad=(27, 22, 27, 17), gap=14)
        head = row()
        self.title = label("邀请同事", 25, INK, 700)
        head.addWidget(self.title)
        head.addStretch()
        self.account = btn("星环茶室", self.settings, "link", h=32)
        self.group = GroupPage(self, service)
        self.groupbtn = btn("飞书群讨论", self.group.show, "link", h=32)
        self.groupbtn.hide()
        service.group_changed.connect(self.group_access)
        head.addWidget(self.groupbtn)
        head.addWidget(self.account)
        base.addLayout(head)
        # B13 home "my todos": minimal metadata only, read-only, manual continue.
        self.home = {}
        self.home_sig = None
        self.codex_ok = None
        self._home_restoring = False
        self.homebox = panel()
        self.homebox.setObjectName("homebox")
        hl = box(self.homebox, pad=(17, 12, 17, 12), gap=8)
        homehead = row()
        self.hometitle = label("我的待办", 17, INK, 700)
        self.hometitle.setObjectName("hometitle")
        homehead.addWidget(self.hometitle)
        homehead.addStretch()
        self.homerefresh = btn("刷新", self.home_refresh, "link", h=30)
        self.homerefresh.setObjectName("homerefresh")
        homehead.addWidget(self.homerefresh)
        hl.addLayout(homehead)
        self.homehint = label("连接星环茶室后显示你的待办", 13, GRAY, 400, True)
        self.homehint.setObjectName("homehint")
        hl.addWidget(self.homehint)
        self.homelist = QListWidget()
        self.homelist.setObjectName("homelist")
        self.homelist.setMaximumHeight(112)
        self.homelist.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.homelist.currentRowChanged.connect(self.home_buttons)
        self.homelist.itemClicked.connect(self.home_pick)
        self.homelist.itemDoubleClicked.connect(self.home_pick)
        hl.addWidget(self.homelist)
        self.homeopen = btn("继续处理", self.home_continue, "primary", h=36)
        self.homeopen.setObjectName("homeopen")
        self.homeopen.setEnabled(False)
        hl.addWidget(self.homeopen)
        base.addWidget(self.homebox)
        self.linkcard = panel()
        l = box(self.linkcard, pad=22, gap=14)
        l.addWidget(label("用星环茶室连接同事", 19, INK, 700))
        self.linkhint = label(
            "首次连接时，在浏览器用员工账号确认这台电脑。之后直接选择同事，双方各自选择已有的 Codex 会话。",
            14,
            GRAY,
            400,
            True,
        )
        l.addWidget(self.linkhint)
        loginrow = row()
        self.connectbtn = btn("连接星环茶室", self.link, "primary", "peer", h=43)
        loginrow.addWidget(self.connectbtn)
        self.retry = btn("已确认，重新检查", self.refresh, "link")
        loginrow.addWidget(self.retry)
        loginrow.addStretch()
        l.addLayout(loginrow)
        base.addWidget(self.linkcard)
        self.error = label("", 13, RUST, 500, True)
        self.error.hide()
        base.addWidget(self.error)
        self.outbound = panel()
        ol = box(self.outbound, pad=17, gap=10)
        line = row()
        line.addWidget(label("与谁讨论", 16, INK, 600))
        line.addStretch()
        self.peer_state = label("通过茶室投递", 12, GRAY)
        line.addWidget(self.peer_state)
        ol.addLayout(line)
        choices = row(gap=12)
        self.to = btn("选择同事", self.choose_person, "plain", "peer", h=62)
        self.to.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.seats = {}
        for mode, side in ((TEA, "A"), (INBOX, "B")):
            seat = Seat(side)
            seat.team = True
            seat.clicked.connect(self.choose_session)
            self.seats[mode] = seat
        choices.addWidget(self.to, 1)
        choices.addWidget(self.seats[TEA], 1)
        ol.addLayout(choices)
        subject = row()
        subject.addWidget(label("讨论主题", 15, INK, 600))
        subject.addStretch()
        self.templates = btn("选用工作场景", self.select_starter, "chip", h=30)
        subject.addWidget(self.templates)
        ol.addLayout(subject)
        self.topic = QPlainTextEdit()
        self.topic.setFont(font(14, 400))
        self.topic.setPlaceholderText("写下要一起解决的问题、已知条件和期望的结果…")
        self.topic.setFixedHeight(81)
        self.topic.textChanged.connect(self.changed)
        ol.addWidget(self.topic)
        roles = row(gap=10)
        self.roles = []
        for i, title in enumerate(("我", "对方")):
            roles.addWidget(label(title, 13, GRAY))
            entry = field("分工", DEFAULT_ROLES[i], 80)
            entry.textChanged.connect(self.changed)
            roles.addWidget(entry, 1)
            self.roles.append(entry)
        ol.addLayout(roles)
        more = row()
        self.rounds = Number(1, 50, 4)
        self.gap = Number(0, 3600, 2)
        for title, ctrl, size in [("轮数", self.rounds, 44), ("间隔（秒）", self.gap, 57)]:
            more.addWidget(label(title, 13, GRAY))
            more.addWidget(ctrl.group(size))
            ctrl.valueChanged.connect(self.changed)
        more.addStretch()
        ol.addLayout(more)
        base.addWidget(self.outbound)

        self.inbound = panel()
        il = box(self.inbound, pad=18, gap=13)
        incoming = row()
        incoming.addWidget(label("待确认邀请", 16, INK, 600))
        incoming.addStretch()
        self.refreshbtn = btn("刷新", self.refresh, "link", h=32)
        incoming.addWidget(self.refreshbtn)
        il.addLayout(incoming)
        self.choose_offer = Method()
        self.choose_offer.setFixedHeight(42)
        self.choose_offer.setMinimumWidth(50)
        self.choose_offer.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.choose_offer.currentIndexChanged.connect(self.selection)
        il.addWidget(self.choose_offer)
        self.description = label("", 15, INK, 500, True)
        self.description.setTextInteractionFlags(Qt.TextSelectableByMouse)
        il.addWidget(self.description)
        self.details = label("", 13, GRAY, 400, True)
        il.addWidget(self.details)
        il.addWidget(self.seats[INBOX])
        base.addWidget(self.inbound)
        self.permissions = panel()
        pl = box(self.permissions, pad=(17, 12, 17, 12), gap=7)
        checkrow = row()
        self.auto = QCheckBox("自动互聊")
        self.auto.setChecked(True)
        self.auto.setFont(font(14, 600))
        self.auto.toggled.connect(self.changed)
        checkrow.addWidget(self.auto)
        self.cost = label("", 13, PINE, 500, True)
        checkrow.addWidget(self.cost, 1)
        pl.addLayout(checkrow)
        self.consent = QCheckBox("同意仅本次使用所选会话并转发答复")
        self.consent.setFont(font(14))
        self.consent.toggled.connect(self.validate)
        pl.addWidget(self.consent)
        pl.addWidget(
            label(
                "仅发送加密话题、分工和本轮答复。模型可能引用已有上下文，请选可共享的会话。",
                12,
                GRAY,
                400,
                True,
            )
        )
        base.addWidget(self.permissions)
        self.explainer = panel()
        how = box(self.explainer, pad=22, gap=12)
        how.addWidget(label("发起一次讨论", 17, INK, 600))
        for n, s in enumerate(
            (
                "选同事和自己的会话，填写话题与轮数。",
                "同事收到邀请后，自己决定接入哪条会话。",
                "保持双方客户端在线。互聊时可以切换窗口、暂停或结束。",
            ),
            1,
        ):
            how.addWidget(label(str(n) + "    " + s, 14, GRAY, 400, True))
        how.addWidget(label("本机保管私钥，茶室转送密文。免共享目录，免邀请码。", 13, PINE, 500, True))
        base.addWidget(self.explainer)
        base.addStretch()
        foot = row(pad=(26, 10, 26, 14), gap=10)
        self.more = btn("其他连接方式", self.other, "link", h=37)
        foot.addWidget(self.more)
        foot.addStretch()
        self.decline = btn("婉拒", self.decline_now)
        self.send = btn("发起邀请", self.submit, "primary", "peer", h=44)
        foot.addWidget(self.decline)
        foot.addWidget(self.send)
        outer.addLayout(foot)
        self.render()

    def other(self):
        from .compose import GUEST, HOST

        menu = QMenu(self)
        menu.addAction("手动邀请 · 共享目录或中转", lambda: self.legacy(HOST))
        menu.addAction("使用旧版邀请码加入", lambda: self.legacy(GUEST))
        menu.exec(self.more.mapToGlobal(self.more.rect().topLeft()))

    def settings(self):
        if not self.connected:
            self.link()
            return
        menu = QMenu(self)
        menu.addAction("管理我的茶室设备", lambda: QDesktopServices.openUrl(QUrl(SITE + "/duet/link")))
        menu.addAction("断开这台电脑", self.disconnect)
        menu.exec(self.account.mapToGlobal(self.account.rect().bottomLeft()))

    def disconnect(self):
        if confirm(
            self, "断开星环茶室", "这台电脑上的茶室互聊将停止。重新使用需要再次确认设备。", "断开"
        ):
            self.service.ask("tea_revoke", lambda _, err: self.message(err))

    def link(self):
        self.connectbtn.setEnabled(False)

        def done(url, err):
            self.connectbtn.setEnabled(True)
            if err:
                self.message(err)
            elif not QDesktopServices.openUrl(QUrl(url)):
                self.message("无法打开浏览器，请检查默认浏览器。")

        self.service.ask("tea_link", done)

    def message(self, s):
        self.error.setText(s)
        self.error.setVisible(bool(s))
        if s:
            self.area.verticalScrollBar().setValue(0)

    def refresh(self):
        self.service.ask("tea_sync", lambda _, err: self.message(err) if err else None)

    def current(self):
        index = self.choose_offer.currentIndex()
        return self.items[index] if 0 <= index < len(self.items) else None

    def group_access(self, state):
        available = self.connected or bool(state.get("label"))
        self.groupbtn.setVisible(available)
        if not available:
            self.group.hide()
        home = state.get("home")
        if isinstance(home, dict):
            self.home_update(home)

    def update_codex(self, ok):
        """Read-only Codex readiness hint for the home card; never replaces home_open checks."""
        self.codex_ok = bool(ok)

    def home_refresh(self):
        def done(_, err):
            if err:
                self.homehint.setText(err)

        self.service.ask("group_home_refresh", done)

    def home_pick(self, item):
        if item is not None and self.homelist.currentItem() is not item:
            self.homelist.setCurrentItem(item)
        self.home_buttons()

    def home_buttons(self, *args):
        if not hasattr(self, "homeopen"):
            return
        item = self.homelist.currentItem()
        meta = item.data(Qt.ItemDataRole.UserRole) if item else None
        enabled = bool(self.home.get("enabled")) and self.connected and bool(meta)
        self.homeopen.setEnabled(enabled)
        self.homeopen.setText("继续核对" if meta and meta.get("opened") else "继续处理")

    def home_update(self, home):
        if not isinstance(home, dict):
            return
        restore = home.get("restore")
        home = dict(home)
        home["restore"] = None
        self.home = home
        connected = bool(self.connected)
        enabled = bool(home.get("enabled"))
        rows = home.get("rows") or []
        opened = home.get("open") or {}
        if not connected:
            hint = "连接星环茶室后显示你的待办"
        elif not enabled:
            hint = home.get("notice") or "当前服务端未启用话题协作，首页待办不可用"
        elif home.get("offline"):
            hint = home.get("notice") or "网络异常，待办列表可能不是最新"
        elif rows:
            hint = home.get("notice") or "点「继续处理」只补齐缺失项，不会自动回答或发布"
        elif home.get("notice"):
            hint = home["notice"]
        else:
            hint = "暂无待办，收到邀请后会出现在这里"
        self.homehint.setText(hint)
        keep = None
        item = self.homelist.currentItem()
        if item is not None:
            keep = (item.data(Qt.ItemDataRole.UserRole) or {}).get("todoId")
        data = []
        for todo_row in rows:
            stamp = time.strftime("%m-%d %H:%M", time.localtime(todo_row["expiresAtMs"] / 1000))
            text = (
                f"{todo_row.get('roomShort') or '房间'} · 话题 {todo_row.get('topicShort') or ''}"
                f" · {todo_row.get('stateText') or todo_row.get('state') or ''} · {stamp} 到期"
            )
            is_open = opened.get("todoId") == todo_row.get("todoId")
            if is_open:
                text += " · 上次未完成"
            meta = {
                "roomId": todo_row["roomId"],
                "todoId": todo_row["todoId"],
                "topicId": todo_row.get("topicId"),
                "opened": is_open,
            }
            data.append((text, meta))
        sig = [x[0] for x in data]
        if self.home_sig != sig:
            self.home_sig = sig
            self.homelist.blockSignals(True)
            try:
                self.homelist.clear()
                for text, meta in data:
                    entry = QListWidgetItem(text)
                    entry.setData(Qt.ItemDataRole.UserRole, meta)
                    entry.setToolTip(text)
                    self.homelist.addItem(entry)
            finally:
                self.homelist.blockSignals(False)
            target = -1
            if keep:
                target = next((i for i, (_, m) in enumerate(data) if m["todoId"] == keep), -1)
            if target < 0 and opened.get("todoId"):
                target = next(
                    (i for i, (_, m) in enumerate(data) if m["todoId"] == opened["todoId"]), -1
                )
            if target < 0 and data:
                target = 0
            if target >= 0:
                self.homelist.setCurrentRow(target)
        self.home_buttons()
        if (
            isinstance(restore, dict)
            and restore.get("roomId")
            and restore.get("todoId")
            and restore.get("stage") == "review"
            and connected
            and not self._home_restoring
        ):
            self._home_restoring = True
            self._home_continue(restore["roomId"], restore["todoId"])

    def home_continue(self):
        item = self.homelist.currentItem()
        meta = item.data(Qt.ItemDataRole.UserRole) if item else None
        if not meta:
            return
        self._home_continue(meta["roomId"], meta["todoId"])

    def _home_continue(self, room_id, todo_id):
        self.service.ask("group_home_open", self._home_done, roomId=room_id, todoId=todo_id)

    def _home_done(self, result, err):
        self._home_restoring = False
        if err:
            self.homehint.setText(err)
            self.message(err)
            return
        if not isinstance(result, dict):
            return
        stage = result.get("stage")
        if stage == "login":
            self.homehint.setText("请先连接星环茶室")
            self.connectbtn.setFocus()
            self.area.verticalScrollBar().setValue(0)
            return
        if stage == "codex":
            self.homehint.setText(result.get("message") or "请先打开 Codex 桌面端并登录")
            return
        if stage == "blocked":
            self.homehint.setText(result.get("message") or "授权已撤销，请重新连接星环茶室")
            return
        if stage in ("session", "choose", "review"):
            self.group.open_resume(result)
            self.group.show()
            self.group.raise_()
            self.group.activateWindow()

    def update_account(self, status):
        if self.device != status["device"] or (self.connected and not status["connected"]):
            self.recipient = None
            self.to.setText("选择同事")
            self.peer_state.setText("通过茶室投递")
            for seat in self.seats.values():
                seat.clear()
            self.topic.clear()
            self.consent.setChecked(False)
        self.device = status["device"]
        self.connected = status["connected"]
        self.account.setText(
            "星环茶室  ·  " + clip(status["account"], 18) if self.connected else "星环茶室"
        )
        self.account.setEnabled(self.connected)
        self.group_access(self.service.last_group or {})
        waiting = status["waiting"]
        self.retry.setVisible(waiting)
        self.connectbtn.setText("重新打开浏览器" if waiting else "连接星环茶室")
        self.linkhint.setText(
            "请在浏览器核对设备编号  " + self.device + "  并确认。授权仅用于星环对话，5 分钟内有效。"
            if waiting
            else "首次连接时，在浏览器用员工账号确认这台电脑。之后直接选择同事，双方各自选择已有的 Codex 会话。"
        )
        if status["items"] != self.items:
            old = self.current()
            self.items = status["items"]
            self.choose_offer.blockSignals(True)
            self.choose_offer.clear()
            for x in self.items:
                self.choose_offer.addItem(clip(x["label"], 24) + "    ·    " + clip(x["topic"], 35))
            if old in self.items:
                self.choose_offer.setCurrentIndex(self.items.index(old))
            self.choose_offer.blockSignals(False)
            if old != self.current():
                self.selection()
        self.message(status["error"])
        self.render()
        self.home_update(self.home)

    def selection(self):
        self.seats[INBOX].clear()
        if self.mode == INBOX:
            self.consent.setChecked(False)
        x = self.current()
        self.description.setText(
            x["topic"] if x else "暂时没有待确认的邀请。收到邀请时，这里会自动更新。"
        )
        self.details.setText(
            (
                "来自 "
                + x["label"]
                + "   ·   "
                + str(x["limit"] // 2)
                + " 轮   ·   间隔 "
                + str(x["gap"])
                + " 秒   ·   "
                + time.strftime("%m-%d %H:%M", time.localtime(x["expires"]))
                + " 前有效\n发起方负责 "
                + x["roles"][0]
                + "\n你负责 "
                + x["roles"][1]
            )
            if x
            else ""
        )
        self.render()

    def switch(self, mode):
        self.mode = mode
        self.consent.setChecked(False)
        self.area.verticalScrollBar().setValue(0)
        self.render()
        if mode == INBOX and self.connected:
            self.refresh()

    def render(self):
        sending = self.mode == TEA
        possible = self.connected and (sending or bool(self.current()))
        self.title.setText("邀请同事" if sending else "收到的邀请")
        self.explainer.setVisible(not self.connected)
        self.linkcard.setVisible(not self.connected)
        self.outbound.setVisible(self.connected and sending)
        self.inbound.setVisible(self.connected and not sending)
        self.permissions.setVisible(possible)
        self.choose_offer.setVisible(bool(self.items))
        self.details.setVisible(bool(self.items))
        self.seats[INBOX].setVisible(bool(self.items))
        if not self.items:
            self.description.setText("暂无邀请。保持星环对话运行，收到邀请时会自动更新。")
        self.decline.setVisible(possible and not sending)
        self.send.setVisible(possible)
        self.send.setText("发起邀请" if sending else "接受并开始")
        self.validate()

    def choose_person(self):
        dlg = People(self, self.service)
        if dlg.exec() == QDialog.Accepted:
            self.recipient = p = dlg.entry
            self.to.setText(clip(name(p), 17))
            self.to.setToolTip(name(p) + "  #" + p["id"][-6:])
            self.peer_state.setText(
                "在线"
                if p["online"]
                else "离线 · 连接后接收"
                if p["enrolled"]
                else "待对方首次连接 · 请保持本机在线"
            )
            self.changed()
        dlg.deleteLater()

    def choose_session(self):
        side = "A" if self.mode == TEA else "B"
        dlg = Picker(self, self.service, side)
        if dlg.exec() == QDialog.Accepted:
            self.seats[self.mode].choose(dlg.result_row)
            self.changed()
        dlg.deleteLater()

    def select_starter(self):
        menu = QMenu(self)
        for s in STARTERS:
            menu.addAction(s.title, lambda checked=False, starter=s: self.apply(starter))
        menu.exec(self.templates.mapToGlobal(self.templates.rect().bottomLeft()))

    def apply(self, starter):
        if self.topic.toPlainText().strip() and not confirm(
            self, "替换当前话题", "将用所选场景替换话题和双方分工。", "替换"
        ):
            return
        self.topic.setPlainText(starter.topic)
        for edit, value in zip(self.roles, starter.roles):
            edit.setText(value)

    def changed(self):
        self.consent.setChecked(False)
        self.validate()

    def validate(self):
        if not hasattr(self, "send"):
            return
        sending = self.mode == TEA
        choice = self.seats[self.mode].choice
        data = self.current()
        turns = self.rounds.value() if sending else data["limit"] // 2 if data else 0
        self.cost.setText(
            "每人最多 "
            + str(turns)
            + " 次回复 · "
            + ("后台接续" if self.auto.isChecked() else "逐条确认")
            + " · 24 小时内有效"
        )
        ready = (
            bool(
                self.recipient
                and self.topic.toPlainText().strip()
                and all(x.text().strip() for x in self.roles)
            )
            if sending
            else bool(data)
        )
        self.send.setEnabled(
            self.connected and ready and bool(choice) and self.consent.isChecked() and not self.busy
        )
        self.decline.setEnabled(not self.busy)

    def decline_now(self):
        x = self.current()
        if not x or self.busy:
            return
        if not confirm(self, "婉拒本次邀请", "拒绝后不会向本机会话投递，其他电脑也不能再接受。", "婉拒"):
            return
        self.service.ask("tea_decline", lambda _, err: self.message(err), rid=x["id"])

    def submit(self):
        if not self.send.isEnabled():
            return
        outgoing = self.mode == TEA
        args = {"tid": self.seats[self.mode].choice["id"], "auto": self.auto.isChecked()}
        if outgoing:
            count = self.rounds.value() * 2
            try:
                topic, roles = validation(
                    self.topic.toPlainText(), [x.text() for x in self.roles], count, self.gap.value()
                )
            except Problem as exc:
                self.message(str(exc))
                return
            args.update(
                recipient=self.recipient["id"],
                topic=topic,
                roles=roles,
                limit=count,
                gap=self.gap.value(),
            )
        else:
            x = self.current()
            args.update(rid=x["id"], expected=x)
        self.busy = True
        self.setEnabled(False)

        def done(rid, err):
            self.busy = False
            self.setEnabled(True)
            self.validate()
            if err:
                self.message(err)
                return
            self.seats[self.mode].clear()
            self.consent.setChecked(False)
            if outgoing:
                self.topic.clear()
                self.recipient = None
                self.to.setText("选择同事")
                self.to.setToolTip("")
                self.peer_state.setText("通过茶室投递")
            self.created.emit(rid)

        self.service.ask("tea_host" if outgoing else "tea_accept", done, **args)
