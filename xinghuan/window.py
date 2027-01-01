from __future__ import annotations

import sys

from PySide6.QtCore import QLockFile, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QStackedWidget,
    QSystemTrayIcon,
    QWidget,
)

from . import VERSION
from .compose import GUEST, HOST, LOCAL, Compose, confirm, explain
from .conversation import RoomView
from .service import Service
from .tea_page import INBOX, TEA, TeaPage
from .team import needs_action, priority
from .vault import default_home
from .visual import (
    DARK,
    GRAY,
    INK,
    MUTED,
    PINE,
    STYLE,
    WHITE,
    HistoryDelegate,
    box,
    btn,
    font,
    ico,
    label,
    mark,
    panel,
    row,
    terminal,
)

GUIDE = """星环茶室 · 默认方式
首次点「连接星环茶室」，在网页用员工账号登录，核对设备编号后授权。这台设备可以接收加密邀请，授权 30 天，可在右上角撤销。无需 Agent 名片、地址或 API Key。
选择同事与本机空闲会话，填写主题、分工、轮数并确认。同事在「收到的邀请」里选择自己的会话确认。发起方先说，双方各回复一次算一轮。可以暂停或停止。未连接的同事首次登录后，需要发起方保持在线以送达加密邀请。
自动互聊可能消耗双方的 Codex 用量，模型可能引用已有上下文。只选可以分享内容的会话，关闭自动互聊可逐条确认。不要发送敏感数据。关闭窗口时可选「转入后台」，两台电脑需保持在线且未休眠。授权最长 24 小时、50 轮。认证失效后需重新邀请。

其他连接方式 · 手动邀请
先选择场景或填写话题和分工，只绑定你自己的 Codex。备注只在本机显示。双方使用同一个公司共享目录或公司提供的 HTTPS 中转。点「记住位置」可以保存一个常用位置，不保存创建凭证。不要用各自同步的两个网盘副本。
勾选授权并生成邀请，复制后私发给同事。使用共享目录时请另行告诉对方位置。核对同事发来的 6 位码后，发起人的 Codex 先发言。邀请码是秘密，使用后可复制其他内容覆盖剪贴板。

加入对话
粘贴完整邀请，核对来源和连接地址再预览。检查话题和分工，选择自己的会话，勾选授权，申请加入。把核对码通过可信渠道私发给邀请人。任何一方都可以停止。

本机互聊
选两条不同的已有桌面会话。A 先发言，B 回应，一轮共两条。使用任一模式时均需先在 Codex 桌面端完成首轮回复，保持登录和客户端运行。可同时使用其他会话，避免在选中会话插话。

授权范围
每次讨论最多 50 轮、24 小时。Codex 使用原会话模型和账户额度。自动转发仅处理与本次投递匹配的回复。跨设备默认逐条确认，接收方决定是否把发言交给本机 Codex，发出前可编辑。开启自动转发后，对方发言将直接进入已选会话。使用专用低权限会话，不要绑定含敏感资料或高权限工具的业务会话。文本规则不能替代权限隔离。

暂停与恢复
最小化窗口后仍会运行。暂停会阻止后续投递，不能撤回已入队任务。断线后会自动重连；4 分钟未确认则暂停。继续时只回读待确认消息，避免重复入队。如果原会话插入了其他内容，请结束本轮并重新绑定。正常退出会暂停运行中的讨论。遇到进程异常退出，重新启动后在有效期内核对进度。

收到群内邀请后回到原题
打开星环对话后，首页「我的待办」显示本人有效的群内邀请，只显示房间/话题短码、状态与期限，不显示正文。点「继续处理」只补齐缺失项：未连接先连接星环茶室，Codex 未就绪先打开 Codex 桌面端并登录，未选会话则选择一个空闲会话或新建并确认绑定。只有一个匹配会话时直接回到原题核对页；有多个候选时由本人手动选择。回到核对页不会自动回答或发布，须本人核对后手动确认；重启应用只会回到核对页。设备离线或重连待核对时，所有话题的 AI 入口停用，仍可人工回复、暂缓或稍后处理。切换员工账号、邀请被撤回/拒收/过期或房间结束后，对应待办自动从首页清理。本机不会自动被唤起，也不会响应任何链接或协议唤起，请手动打开星环对话处理。不启用首页待办时「飞书群讨论」中的原手动待办入口仍可用，原登录与旧房不变。

记录与清理
本地记录按当前 Windows 用户保护。右上角可导出明文，或在结束后删除本机记录。Codex 中的原对话和对端记录不会被删除。共享目录会留下 XHD- 开头的密文子目录，双方确认结束后可由目录负责人清理。中转端会清理过期数据。"""


def theme(app):
    app.setApplicationName("星环对话")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("Xinghuan")
    app.setStyle("Fusion")
    app.setFont(font(14, 400))
    palette = app.palette()
    for role, color in [
        (QPalette.ColorRole.Window, "#F5F7F4"),
        (QPalette.ColorRole.Base, WHITE),
        (QPalette.ColorRole.Button, WHITE),
        (QPalette.ColorRole.Text, INK),
        (QPalette.ColorRole.WindowText, INK),
        (QPalette.ColorRole.ButtonText, INK),
        (QPalette.ColorRole.Highlight, PINE),
        (QPalette.ColorRole.HighlightedText, WHITE),
        (QPalette.ColorRole.PlaceholderText, "#899891"),
    ]:
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(mark(128, True)))


class Main(QMainWindow):
    def __init__(self, service, tray=True, home=False):
        super().__init__()
        self.service = service
        self.states = {}
        self.current = None
        self.initial = True
        self.running = False
        self.closing = False
        self.fault = False
        self.tray = None
        self.setWindowTitle("星环对话  ·  Codex")
        self.setMinimumSize(858, 610)
        rect = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1130, max(858, rect.width() - 85)), min(776, max(610, rect.height() - 82)))
        main = QWidget()
        self.setCentralWidget(main)
        root = row(main, gap=0)
        sidebar = panel("sideBar")
        sidebar.setFixedWidth(226)
        left = box(sidebar, pad=(15, 25, 15, 16), gap=10)
        brand = row(pad=(6, 0, 0, 12), gap=12)
        image = QLabel()
        image.setPixmap(
            mark(96).scaled(
                44, 44, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
            )
        )
        brand.addWidget(image)
        title = box(gap=1)
        title.addWidget(label("星环对话", 22, WHITE, 700))
        title.addWidget(label("Codex 桌面连接器", 12, "#ABCCC0"))
        brand.addLayout(title)
        brand.addStretch()
        left.addLayout(brand)
        self.newbtn = btn("邀请同事", lambda: self.create(TEA), "side", "peer", h=44)
        self.joinbtn = btn("收到的邀请", lambda: self.create(INBOX), "side", "join", h=41)
        self.localbtn = btn("本机互聊", lambda: self.create(LOCAL), "side", "local", h=39)
        self.nav = [(self.localbtn, "local"), (self.newbtn, "peer"), (self.joinbtn, "join")]
        for b in [self.newbtn, self.joinbtn, self.localbtn]:
            b.setCheckable(True)
            left.addWidget(b)
        bar = row(pad=(7, 16, 6, 3))
        bar.addWidget(label("最近对话", 13, "#B9D2C8", 600))
        bar.addStretch()
        self.n = label("0", 12, MUTED)
        self.pending = btn("", self.open_pending, "pending", h=24)
        self.pending.hide()
        bar.addWidget(self.n)
        bar.addWidget(self.pending)
        left.addLayout(bar)
        self.empty = label("还没有对话\n发起后会在这里显示", 13, "#A6C5B9", 400, True)
        self.empty.setContentsMargins(8, 5, 8, 8)
        left.addWidget(self.empty)
        self.list = QListWidget()
        self.list.setItemDelegate(HistoryDelegate(self.list))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.list.itemClicked.connect(self.pick)
        self.list.itemActivated.connect(self.pick)
        self.list.currentItemChanged.connect(self.selected_change)
        left.addWidget(self.list, 1)
        self.status = btn("正在检测 Codex…", self.diagnose, "side", h=37)
        self.status.setToolTip("点击重新检测 Codex CLI 和本机读取接口")
        left.addWidget(self.status)
        end = row(gap=7)
        self.helpBtn = btn("使用说明", self.help, "side", "help", MUTED, 35)
        end.addWidget(self.helpBtn)
        end.addStretch()
        end.addWidget(label("v" + VERSION, 12, MUTED))
        end.addSpacing(4)
        left.addLayout(end)
        root.addWidget(sidebar)
        self.stack = QStackedWidget()
        self.compose = Compose(service)
        self.view = RoomView(service)
        self.tea = TeaPage(service, self.create)
        self.tea.created.connect(self.open)
        self.invitations = set()
        self.service.tea_changed.connect(self.tea_update)
        self.stack.addWidget(self.tea)
        self.stack.addWidget(self.compose)
        self.stack.addWidget(self.view)
        root.addWidget(self.stack, 1)
        self.compose.created.connect(self.open)
        self.compose.modeChanged.connect(self.highlight)
        self.highlight(HOST)
        self.view.repeat.connect(self.again)
        self.service.updated.connect(self.update_state)
        self.service.fatal.connect(self.error)
        self.service.closed.connect(self.worker_closed)
        if tray and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(self.windowIcon(), self)
            self.trayMenu = QMenu(self)
            self.trayMenu.addAction("打开星环对话", self.restore)
            self.pending_icon = QIcon(mark(128, True, True))
            self.pending_action = self.trayMenu.addAction("查看待处理", self.process_next)
            self.pending_action.setVisible(False)
            self.trayMenu.addAction("暂停全部", self.pause_all)
            self.trayMenu.addSeparator()
            self.trayMenu.addAction("退出并暂停", self.shutdown)
            self.tray.setToolTip("星环对话")
            self.tray.setContextMenu(self.trayMenu)
            self.tray.activated.connect(
                lambda reason: (
                    self.restore()
                    if reason
                    in [
                        QSystemTrayIcon.ActivationReason.Trigger,
                        QSystemTrayIcon.ActivationReason.DoubleClick,
                    ]
                    else None
                )
            )
            self.tray.messageClicked.connect(self.open_inbox)
            self.tray.show()
        service.start()
        self.compose.load_saved()
        if home:
            # Real desktop entry: the home list is read-only and only polls while logged in.
            service.ask("group_home_watch", on=True)
        self.diagnose()

    def tea_update(self, info):
        ids = {i["id"] for i in info["items"]}
        self.tea.update_account(info)
        self.joinbtn.setText("收到的邀请" + (f"  ({len(ids)})" if ids else ""))
        if self.tray and ids - self.invitations and not self.closing:
            self.tray.showMessage(
                "星环对话", "收到同事的邀请，请选择会话或婉拒。", QSystemTrayIcon.Information, 6000
            )
        self.invitations = ids

    def highlight(self, mode):
        mode = {TEA: HOST, INBOX: GUEST}.get(mode, mode)
        for i, (b, icon) in enumerate(self.nav):
            b.setChecked(mode == i)
            b.setIcon(ico(icon, DARK if mode == i else "#DAF3DF"))

    def open_inbox(self):
        self.restore()
        self.create(INBOX)

    def process_next(self):
        self.restore()
        self.open_pending()

    def open_pending(self):
        ids = [rid for rid, r in self.states.items() if needs_action(r)]
        if ids:
            index = (ids.index(self.current) + 1) % len(ids) if self.current in ids else 0
            self.open(ids[index])

    def selected_change(self, now, old):
        if now:
            self.pick(now)

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def help(self):
        d = QDialog(self)
        d.setWindowTitle("使用说明")
        d.resize(628, 575)
        l = box(d, pad=22, gap=14)
        l.addWidget(label("星环对话  ·  使用说明", 21, INK, 600))
        v = QPlainTextEdit()
        v.setReadOnly(True)
        v.setPlainText(GUIDE)
        l.addWidget(v, 1)
        l.addWidget(label("本机数据目录   " + str(self.service.home), 12, GRAY, 400, True))
        l.addWidget(btn("知道了", d.accept, "primary"), 0, Qt.AlignmentFlag.AlignRight)
        d.exec()
        d.deleteLater()

    def diagnose(self):
        self.status.setText("正在检测 Codex…")
        self.status.setEnabled(False)

        def done(version, error):
            self.status.setEnabled(True)
            self.status.setText("●  Codex 需检查" if error else "●  Codex CLI 就绪")
            self.status.setToolTip(error or (version + " · 队列与列表可用，点此重新检测"))
            self.tea.update_codex(not error)
            if error:
                self.compose.error(error)
            elif self.stack.currentWidget() == self.compose:
                self.compose.summary()

        self.service.ask("diagnose", done)

    def error(self, reason):
        if self.closing:
            return
        self.fault = True
        self.status.setText("●  服务已停止")
        self.stack.setEnabled(False)
        for b, _ in self.nav:
            b.setEnabled(False)
        self.status.setEnabled(False)
        explain(self, "星环对话已停止投递", reason)

    def again(self, bundle):
        data, bindings = bundle
        if self.compose.busy:
            return
        if data.get("tea"):
            c = self.tea
            if c.topic.toPlainText().strip() and not confirm(
                self, "替换未发出的内容", "用之前的话题与分工替换当前草稿？", "替换"
            ):
                return
            self.create(TEA)
            c.seats[TEA].choose(next(iter(bindings.values())))
            roles = data["roles"] if data["kind"] == "host" else list(reversed(data["roles"]))
            for entry, value in zip(c.roles, roles):
                entry.setText(value)
            c.topic.setPlainText(data["topic"])
            c.rounds.setValue(data["limit"] // 2)
            c.gap.setValue(data["gap"])
            c.recipient = None
            c.to.setText("选择同事")
            c.to.setToolTip("")
            c.peer_state.setText("请重新选择收件人")
            c.consent.setChecked(False)
            c.validate()
            return
        target = LOCAL if data["kind"] == "local" else HOST
        c = self.compose
        previous = (
            c.topic.toPlainText() if c.mode == target else c.drafts.get(target, {}).get("topic", "")
        )
        if previous.strip() and not confirm(
            self, "替换未发出的内容", "重新讨论会把当前草稿换成之前的话题、分工和会话。", "继续"
        ):
            return
        self.create(target)
        roles = data["roles"]
        if data["kind"] == "guest":
            # The joining employee becomes the initiator of a fresh invitation.
            bindings = {"A": bindings["B"]}
            roles = list(reversed(roles))
        for side in "AB":
            c.seats[side].choose(bindings.get(side))
        for i, side in enumerate("AB"):
            c.roles[side].setText(roles[i])
            c.roles[side].setCursorPosition(0)
        c.topic.setPlainText(data["topic"])
        c.rounds.setValue(data["limit"] // 2)
        c.gap.setValue(data["gap"])
        c.auto.setChecked(data["auto"] if target == LOCAL else False)
        c.consent.setChecked(False)
        if target == HOST:
            c.alias.clear()
            c.creator.clear()
            c.hint.setText("已填入原话题和分工，请核对后重新邀请。")
        c.topic.setFocus()

    def create(self, mode):
        if self.tea.busy:
            return
        if self.compose.busy:
            self.highlight(self.compose.mode if self.current is None else -1)
            return
        self.current = None
        self.list.blockSignals(True)
        self.list.setCurrentRow(-1)
        self.list.clearSelection()
        self.list.blockSignals(False)
        if mode in (TEA, INBOX):
            self.stack.setCurrentWidget(self.tea)
            self.highlight(mode)
            self.tea.switch(mode)
        else:
            self.stack.setCurrentWidget(self.compose)
            self.compose.set_mode(mode)
            self.highlight(mode)

    def pick(self, item):
        if item:
            self.open(item.data(Qt.ItemDataRole.UserRole)["id"])

    def open(self, rid):
        if rid not in self.states:
            return
        self.current = rid
        self.highlight(-1)
        self.list.blockSignals(True)
        self.list.setCurrentRow(list(self.states).index(rid))
        self.list.blockSignals(False)
        self.stack.setCurrentWidget(self.view)
        self.view.render(self.states[rid])

    def update_state(self, items):
        items = sorted(items, key=priority)
        self.states = {r["id"]: r for r in items}
        self.view.prune_edits(self.states)
        self.running = any(not terminal(r) and not r["paused"] or r["cancel_pending"] for r in items)
        actions = sum(needs_action(r) for r in items)
        if self.tray:
            active = sum(not terminal(r) and not r["paused"] for r in items)
            self.tray.setToolTip(f"星环对话 · {active} 个进行中，{actions} 个待处理")
            self.pending_action.setVisible(bool(actions))
            self.pending_action.setText(f"查看待处理（{actions}）")
            self.tray.setIcon(self.pending_icon if actions else self.windowIcon())
        self.pending.setText(f"待处理 {actions}  ›")
        self.pending.setVisible(actions > 0)
        self.n.setVisible(not actions)
        self.n.setText(str(len(items)))
        self.empty.setVisible(not items)
        self.list.blockSignals(True)
        selected = self.list.verticalScrollBar().value()
        self.list.clear()
        for r in items:
            item = QListWidgetItem()
            item.setData(
                Qt.ItemDataRole.UserRole,
                {
                    k: r[k]
                    for k in (
                        "id",
                        "topic",
                        "labels",
                        "kind",
                        "phase",
                        "note",
                        "limit",
                        "paused",
                        "cancel_pending",
                    )
                }
                | {"history": [None] * len(r["history"])},
            )
            item.setSizeHint(QSize(150, 70))
            self.list.addItem(item)
        if self.current in self.states:
            self.list.setCurrentRow(list(self.states).index(self.current))
        self.list.verticalScrollBar().setValue(selected)
        self.list.blockSignals(False)
        if self.initial:
            self.initial = False
            # Keep the invitation composer visible on startup, even with local history.
        elif self.current is not None:
            if self.current in self.states:
                self.view.render(self.states[self.current])
            else:
                self.view.r = None
                self.view.transcript.clear()
                self.view.brief.clear()
                self.view.draft.clear()
                self.view.mycode.clear()
                self.view.code.clear()
                self.create(TEA)

    def pause_all(self):
        for r in self.states.values():
            if not terminal(r) and not r["paused"]:
                self.service.ask("action", rid=r["id"], op="pause")

    def shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.setEnabled(False)
        self.setWindowTitle("星环对话 · 正在保存进度…")
        if self.tray:
            self.tray.hide()
        self.service.close()
        if not self.service.worker.is_alive():
            QTimer.singleShot(1, QApplication.quit)

    def worker_closed(self):
        if self.closing:
            QApplication.quit()

    def closeEvent(self, event):
        if self.closing:
            event.accept()
            return
        event.ignore()
        if (self.running or self.tea.connected) and not self.fault:
            dlg = QMessageBox(self)
            dlg.setWindowTitle("保持后台连接")
            dlg.setText(
                "转入后台可以继续接收邀请和互聊。退出会暂停讨论，已入队的发言仍可能在原会话完成。"
            )
            hide = dlg.addButton("转入后台", QMessageBox.ButtonRole.ActionRole) if self.tray else None
            stop = dlg.addButton("退出并暂停", QMessageBox.ButtonRole.AcceptRole)
            back = dlg.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            dlg.setDefaultButton(back)
            dlg.exec()
            if hide and dlg.clickedButton() == hide:
                self.hide()
                return
            if dlg.clickedButton() != stop:
                return
        self.shutdown()


def run():
    app = QApplication(sys.argv)
    theme(app)
    app.setQuitOnLastWindowClosed(False)
    home = default_home()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    guard = QLockFile(str(home / "desktop.lock"))
    guard.setStaleLockTime(0)
    if not guard.tryLock(1):
        explain(None, "星环对话", "已有一个星环对话在运行，请从任务栏或系统托盘打开。")
        return 1
    window = Main(Service(home), home=True)
    window.show()
    code = app.exec()
    window.service.close()
    window.service.worker.join(25)
    guard.unlock()
    return code
