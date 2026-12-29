from __future__ import annotations

import html
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QDialog,
    QFileDialog,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QSizePolicy,
    QTextBrowser,
    QWidget,
)

from .compose import confirm, explain, field
from .team import invite_text
from .visual import GRAY, INK, PINE, RUST, box, btn, font, ico, label, panel, row, state_name, terminal
from .wire import decode_invite


def fmt(t, short=False):
    return time.strftime("%H:%M:%S" if short else "%Y-%m-%d %H:%M", time.localtime(t))


def shorten(v, n):
    s = " ".join(v.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def summary_text(r):
    return (
        ("星环茶室  ·  " if r.get("tea") else "")
        + {"local": "本机互聊", "host": "我发起的讨论", "guest": "同事邀请的讨论"}[r["kind"]]
        + "   ·   "
        + str(r["limit"] // 2)
        + " 轮   ·   间隔 "
        + str(r["gap"])
        + " 秒   ·   "
        + ("自动转发" if r["auto"] else ("发出前确认" if r["kind"] == "local" else "收发均确认"))
    )


def export_text(r):
    lines = [
        "星环对话     " + fmt(r["created"]),
        summary_text(r),
        "",
        "话题",
        r["topic"],
        "",
        "A   " + r["roles"][0],
        "B   " + r["roles"][1],
        "",
    ]
    for m in r["history"]:
        lines.extend([f"{m['n']:02d}   {m['side']}   {fmt(m['at'])}", m["body"], ""])
    return "\n".join(lines)


def status_text(r):
    if r["note"]:
        return r["note"]
    if r["reason"]:
        return r["reason"]
    if r.get("tea") and r["phase"] == "invited":
        return (
            "邀请已加密送达，等待对方选择会话"
            if r["delivered"]
            else "等待同事首次连接茶室，请保持本机在线"
        )
    if r.get("tea") and r["phase"] == "joining":
        return "正在确认接收设备"
    side = "AB"[len(r["history"]) % 2]
    if r["phase"] == "ready":
        if (r["kind"] == "host" and side == "B") or (r["kind"] == "guest" and side == "A"):
            return "等待同事的 Codex 回复"
        seconds = int(max(0, r["due"] - time.time()) + 0.99)
        return f"{seconds} 秒后轮到 {side}" if seconds else "准备交给会话 " + side
    return {
        "confirming": "等待对方收到最后一条发言",
        "acknowledging": "正在确认已收到最后一条发言",
        "waiting": f"等候会话 {side} 回复，暂时断开时只回读原消息",
        "deliver": f"正在交付 {side} 的回复",
        "review": "检查下方内容，确认后才会发出",
        "incoming": "对方发言已到达，尚未交给本机 Codex",
        "confirm": "收到加入请求，请与你邀请的同事核对身份",
        "invited": "邀请已生成，等待同事加入",
        "joined": "等待邀请人输入你提供的核对码",
        "joining": "正在请求加入",
        "authorizing": "正在确认配对",
        "offer": "正在创建邀请",
    }.get(r["phase"], state_name(r))


def details(parent, r):
    dlg = QDialog(parent)
    dlg.setWindowTitle("对话详情")
    dlg.resize(565, 526)
    l = box(dlg, pad=22, gap=14)
    l.addWidget(label("对话详情", 21, INK, 700))
    v = QPlainTextEdit()
    v.setReadOnly(True)
    v.setPlainText(
        "\n".join(
            [
                r["topic"],
                "",
                summary_text(r),
                "创建于 " + fmt(r["created"]),
                "截止于 " + fmt(r["expires"]),
                "",
                *[f"{s}   {r['labels'][s]}   ·   {r['roles'][i]}" for i, s in enumerate("AB")],
                "",
                "活动记录",
                *[fmt(ev["at"], True) + "    " + ev["event"] for ev in r["trace"]],
            ]
        )
    )
    l.addWidget(v, 1)
    l.addWidget(btn("返回对话", dlg.accept, "primary"), 0, Qt.AlignmentFlag.AlignRight)
    dlg.exec()
    dlg.deleteLater()


def bubbles(r):
    def escaped(s):
        return html.escape(s, quote=True).replace("\n", "<br/>")

    parts = []
    for m in r["history"]:
        side = m["side"]
        a = side == "A"
        clr = PINE if a else RUST
        bg = "#E5F4EB" if a else "#FBEFE4"
        stamp = escaped(fmt(m["at"], True))
        who = escaped(shorten(r["labels"][side], 23))
        align = "left" if a else "right"
        # All message text is escaped. No remote content, links or images.
        parts.append(f"""<table width="100%" cellspacing="0" cellpadding="0"><tr>
            <td align="{align}"><p align="{align}" style="color:#708077;font-size:12px;">
            <a name="msg{m["n"]}"></a><span style="font-size:13px;font-weight:600;color:{clr}">{side} &nbsp;{who}</span>
            &nbsp; · &nbsp;{stamp}&nbsp; · &nbsp;第 {m["n"]} 条</p></td></tr><tr><td height="6"></td></tr></table>
            <table width="100%" cellspacing="0" cellpadding="0"><tr>
            {"" if a else '<td width="13%"></td>'}
            <td width="87%"><table width="100%" cellspacing="0" cellpadding="14"><tr>
            <td bgcolor="{bg}"><p style="color:#1C372F;font-size:15px;line-height:145%">{escaped(m["body"])}</p></td>
            </tr></table></td>{'<td width="13%"></td>' if a else ""}
            </tr><tr><td height="20"></td></tr></table>""")
    return "".join(parts)


class RoomView(QWidget):
    repeat = Signal(object)

    def __init__(self, service):
        super().__init__()
        self.service = service
        self.r = None
        self.key = None
        self.old_phase = None
        self.setObjectName("page")
        l = box(self, pad=(30, 25, 30, 22), gap=15)
        head = row()
        self.title = label("讨论", 22, INK, 700)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.title, 1)
        self.pause = btn("暂停", self.toggle, "plain", "pause")
        self.stop = btn("结束", self.stop_room, "danger", "stop", RUST)
        self.again = btn("再讨论", self.restart, "primary", "plus")
        self.info = btn("详情", lambda: details(self, self.r), "plain", "log")
        self.more = btn("", self.show_menu, "plain", "more")
        self.more.setAccessibleName("更多操作")
        self.more.setFixedWidth(46)
        for w in [self.pause, self.stop, self.again, self.info, self.more]:
            head.addWidget(w)
        l.addLayout(head)
        self.sub = label("", 13, GRAY)
        l.addWidget(self.sub)
        status = panel("card")
        s = box(status, pad=(17, 12, 17, 12), gap=9)
        bar = row()
        self.pill = label("", 14, PINE, 600)
        bar.addWidget(self.pill)
        self.status = label("", 13, GRAY, 400, True)
        bar.addWidget(self.status, 1)
        self.count = label("", 13, GRAY, 500)
        bar.addWidget(self.count)
        s.addLayout(bar)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.progress.setStyleSheet(
            "QProgressBar{background:#E9EEE9;border:0;border-radius:2px;}QProgressBar::chunk{background:#2D916F;border-radius:2px;}"
        )
        s.addWidget(self.progress)
        l.addWidget(status)
        self.share = panel("hint")
        sh = box(self.share, pad=16, gap=10)
        self.shareTitle = label("", 16, PINE, 600, True)
        sh.addWidget(self.shareTitle)
        self.shareHint = label("", 13, GRAY, 400, True)
        sh.addWidget(self.shareHint)
        sr = row()
        self.code = field("请填写来自同事的 6 位核对码", maxlen=6)
        self.code.setFixedWidth(245)
        sr.addWidget(self.code)
        self.mycode = label("", 23, INK, 700)
        self.mycode.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        sr.addWidget(self.mycode)
        self.copy = btn("复制邀请说明", self.copy_invite, "primary", "copy")
        self.copy_only = btn("仅复制邀请码", lambda: self.copy_invite(True), "plain")
        self.copy_pin = btn("复制核对码", self.copy_code, "primary", "copy")
        self.pair = btn("核对并开始", self.verify, "primary", "check")
        sr.addWidget(self.copy)
        sr.addWidget(self.copy_only)
        sr.addWidget(self.copy_pin)
        sr.addWidget(self.pair)
        sr.addStretch()
        sh.addLayout(sr)
        l.addWidget(self.share)
        mid = panel("card")
        ml = box(mid, pad=(17, 14, 17, 12), gap=12)
        names = row()
        self.names = {}
        for i, side in enumerate("AB"):
            w = label("", 14, PINE if i == 0 else RUST, 600)
            w.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            if i:
                w.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.names[side] = w
            names.addWidget(w, 1)
        ml.addLayout(names)
        self.transcript = QTextBrowser()
        self.transcript.setOpenExternalLinks(False)
        self.transcript.setOpenLinks(False)
        self.transcript.setStyleSheet("QTextBrowser {border:none;background:white;padding:1px;}")
        self.transcript.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.transcript.setMinimumHeight(65)
        self.transcript.setSizeAdjustPolicy(QAbstractScrollArea.SizeAdjustPolicy.AdjustIgnored)
        self.brief = QPlainTextEdit()
        self.brief.setReadOnly(True)
        self.brief.setMinimumHeight(58)
        self.brief.setFont(font(14, 400))
        self.brief.setStyleSheet(
            "QPlainTextEdit {background:#F6FAF7; border:none; color:#355447; padding:11px;}"
        )
        ml.addWidget(self.brief, 1)
        self.empty = label("等待首次发言", 14, GRAY, 400, True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        ml.addWidget(self.empty, 1)
        ml.addWidget(self.transcript, 1)
        l.addWidget(mid, 1)
        self.review = panel("notice")
        rv = box(self.review, pad=14, gap=8)
        rr = row()
        self.reviewTitle = label("", 14, RUST, 600)
        rr.addWidget(self.reviewTitle)
        rr.addStretch()
        self.locate = btn("定位原文", self.position_latest, "plain", h=36)
        rr.addWidget(self.locate)
        self.edit_button = btn("展开编辑", self.edit_long, "plain", h=36)
        rr.addWidget(self.edit_button)
        self.approve = btn("确认发出", self.approve_msg, "primary", "check", h=36)
        rr.addWidget(self.approve)
        rv.addLayout(rr)
        self.edits = {}
        self.draft = QPlainTextEdit()
        self.draft.textChanged.connect(self.track_edit)
        self.draft.setFixedHeight(102)
        self.draft.setTabChangesFocus(True)
        rv.addWidget(self.draft)
        l.addWidget(self.review)
        self.line = label("", 12, GRAY, 400, True)
        bottom = row()
        bottom.addWidget(self.line, 1)
        self.last = btn("复制末条回复", self.copy_last, "plain", "copy", h=36)
        self.export_button = btn("导出讨论", self.export, "plain", "save", h=36)
        bottom.addWidget(self.last)
        bottom.addWidget(self.export_button)
        l.addLayout(bottom)
        self.timer = QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.clock)
        self.timer.start()

    def track_edit(self):
        # Only local, still-unapproved changes, isolated by room and message number.
        if not self.r or self.r["phase"] != "review":
            return
        key = (self.r["id"], len(self.r["history"]))
        text = self.draft.toPlainText()
        if text != self.r["review"]:
            self.edits[key] = text
        else:
            self.edits.pop(key, None)

    def prune_edits(self, states):
        for rid, n in tuple(self.edits):
            current = states.get(rid)
            if not current or current["phase"] != "review" or len(current["history"]) != n:
                del self.edits[(rid, n)]

    def show_menu(self):
        menu = QMenu(self)
        save = menu.addAction(ico("save", PINE), "导出已交付的对话")
        save.setEnabled(bool(self.r["history"]))
        delete = menu.addAction(ico("trash", RUST), "删除本机记录")
        delete.setEnabled(terminal(self.r) and not self.r["cancel_pending"])
        choice = menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        if choice == save:
            self.export()
        elif choice == delete:
            self.delete_room()
        menu.deleteLater()

    def export(self):
        r = self.r
        if not r:
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            "导出本次对话，明文文件请妥善保管",
            "星环对话-" + r["id"][:8] + ".txt",
            "文本文件 (*.txt)",
        )
        if path:
            try:
                Path(path).write_text(export_text(r), encoding="utf-8-sig")
            except OSError:
                explain(self, "导出未完成", "请检查文件权限或换个位置。")

    def restart(self):
        if self.r:
            data = self.r
            self.service.ask(
                "binding",
                lambda out, err: (
                    self.repeat.emit((data, out)) if not err else explain(self, "未能读取", err)
                ),
                rid=data["id"],
            )

    def apply(self, op, value=""):
        if not self.r:
            return
        rid = self.r["id"]

        def finished(data, err):
            if err:
                explain(self, "操作未完成", err)

        self.service.ask("action", finished, rid=rid, op=op, value=value)

    def delete_room(self):
        if confirm(
            self,
            "删除本机记录",
            "将删除本次在星环对话中的记录。Codex 原会话及对方的记录会保留。",
            "删除",
        ):
            self.apply("delete")

    def toggle(self):
        if self.r:
            self.apply("resume" if self.r["paused"] else "pause")

    def stop_room(self):
        if confirm(
            self,
            "结束本次讨论",
            "停止后不再发送新内容，已入队的任务仍可能完成。跨设备时需要对方在线收到结束通知。",
            "结束对话",
        ):
            self.apply("stop")

    def position_latest(self):
        if self.r and self.r["history"]:
            self.transcript.scrollToAnchor("msg" + str(len(self.r["history"])))

    def edit_long(self):
        r = self.r
        if not r or r["phase"] != "review" or r["paused"]:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑待发回复")
        dlg.resize(650, 515)
        lay = box(dlg, pad=21, gap=12)
        lay.addWidget(label("编辑待发回复", 20, INK, 600))
        edit = QPlainTextEdit()
        edit.setFont(font(15, 400))
        edit.setPlainText(self.draft.toPlainText())
        edit.setAccessibleName("编辑待发回复")
        lay.addWidget(edit, 1)
        bottom = row()
        bottom.addWidget(label("应用后仍需在讨论页确认发送。", 13, GRAY), 1)
        bottom.addWidget(btn("取消", dlg.reject))
        bottom.addWidget(btn("应用修改", dlg.accept, "primary"))
        lay.addLayout(bottom)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            if (
                self.r
                and self.r["id"] == r["id"]
                and self.r["phase"] == "review"
                and len(self.r["history"]) == len(r["history"])
            ):
                self.draft.setPlainText(edit.toPlainText())
            else:
                explain(self, "讨论状态已变化", "这条发言已失效，未应用修改。")
        dlg.deleteLater()

    def approve_msg(self):
        if self.r and self.r["phase"] == "incoming":
            self.apply("accept_input")
        else:
            self.apply("approve", self.draft.toPlainText())

    def verify(self):
        self.apply("confirm", self.code.text().strip())

    @staticmethod
    def copy_feedback(button, text, label):
        QApplication.clipboard().setText(text)
        button.setText("已复制")
        QTimer.singleShot(1800, lambda: button.setText(label))

    def copy_code(self):
        if self.r and self.r["phase"] == "joined" and self.r["own_code"]:
            self.copy_feedback(self.copy_pin, self.r["own_code"], "复制核对码")

    def copy_last(self):
        if self.r and self.r["phase"] == "done" and self.r["history"]:
            self.copy_feedback(self.last, self.r["history"][-1]["body"], "复制末条回复")

    def copy_invite(self, only=False):
        rid = self.r["id"]

        def got(token, error):
            if (
                not self.r
                or self.r["id"] != rid
                or self.r["phase"] != "invited"
                or self.r["paused"]
                or not self.isVisible()
            ):
                return
            if error:
                explain(self, "无法复制", error)
            else:
                if only:
                    self.copy_feedback(self.copy_only, token, "仅复制邀请码")
                else:
                    content = invite_text(token, decode_invite(token)["mode"] == "folder")
                    self.copy_feedback(self.copy, content, "复制邀请说明")

        self.service.ask("invite", got, rid=rid)

    def clock(self):
        if not self.isVisible() or not self.r:
            return
        self.status.setText(status_text(self.r))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.titles()

    def titles(self):
        if not self.r:
            return
        for side, name in self.names.items():
            tx = side + "    " + self.r["labels"][side]
            name.setText(
                name.fontMetrics().elidedText(
                    tx, Qt.TextElideMode.ElideRight, max(90, (self.width() - 125) // 2)
                )
            )
        self.title.setText(
            self.title.fontMetrics().elidedText(
                " ".join(self.r["topic"].split()),
                Qt.TextElideMode.ElideRight,
                max(120, self.width() - 398),
            )
        )

    def render(self, r):
        changed = self.r is None or self.r["id"] != r["id"]
        self.r = r
        if changed:
            self.code.clear()
            self.copy.setText("复制邀请说明")
            self.copy_only.setText("仅复制邀请码")
            self.copy_pin.setText("复制核对码")
            self.last.setText("复制末条回复")
            self.old_phase = None
        t = terminal(r)
        p = r["phase"]
        paused = r["paused"]
        self.titles()
        self.sub.setText(summary_text(r) + "   ·   " + fmt(r["created"]))
        self.pill.setText(state_name(r))
        self.status.setText(status_text(r))
        self.count.setText(f"{len(r['history'])} / {r['limit']} 条")
        self.progress.setMaximum(r["limit"])
        self.progress.setValue(len(r["history"]))
        self.pause.setVisible(not t)
        self.stop.setVisible(not t)
        self.again.setVisible(t)
        self.again.setToolTip(
            "沿用你自己的会话与分工，发起一份新邀请"
            if r["kind"] != "local"
            else "用原来的两条会话开始另一场讨论"
        )
        self.pause.setText("继续" if paused else "暂停")
        self.pause.setIcon(ico("play" if paused else "pause", PINE))
        self.share.setVisible(not r.get("tea") and p in ("invited", "joined", "confirm"))
        self.code.setVisible(p == "confirm")
        self.pair.setVisible(p == "confirm")
        self.mycode.setVisible(p == "joined")
        self.copy.setVisible(p == "invited")
        self.copy_only.setVisible(p == "invited")
        self.copy_pin.setVisible(p == "joined")
        self.last.setVisible(p == "done" and bool(r["history"]))
        self.export_button.setVisible(t and bool(r["history"]))
        if p != "joined":
            self.mycode.clear()
        if p != "confirm":
            self.code.clear()
        self.share.setEnabled(not paused)
        if p == "invited":
            self.shareTitle.setText("下一步，私发邀请给「" + r["labels"]["B"] + "」")
            self.shareHint.setText(
                "邀请说明包含操作方法和一次性邀请码，不含话题、备注或共享路径。使用共享目录时请另行告知位置。"
            )
        elif p == "joined":
            self.shareTitle.setText("将下方 6 位核对码私发给邀请人")
            self.shareHint.setText("邀请人核对后开始讨论。请通过你们已确认的联系方式传递。")
            self.mycode.setText(r["own_code"])
        elif p == "confirm":
            self.shareTitle.setText("向「" + r["labels"]["B"] + "」确认 6 位核对码")
            self.shareHint.setText("只填写你从预期同事处收到的核对码。来源不符请结束对话。")
        self.review.setVisible(p in ("incoming", "review"))
        self.draft.setReadOnly(p == "incoming")
        self.draft.setVisible(p == "review")
        self.draft.setFixedHeight(146 if self.height() >= 690 else 102)
        self.locate.setVisible(p == "incoming")
        self.edit_button.setVisible(p == "review")
        self.approve.setText(
            "交给本机 Codex" if p == "incoming" else "发送给同事" if r["kind"] != "local" else "确认发出"
        )
        self.review.setEnabled(not paused)
        current = (r["id"], p, len(r["history"]))
        if p == "review" and self.old_phase != current:
            key = (r["id"], len(r["history"]))
            self.draft.setPlainText(self.edits.get(key, r["review"]))
            self.reviewTitle.setText(
                "检查我的回复，发出前可修改"
                if r["kind"] != "local"
                else "检查 " + "AB"[len(r["history"]) % 2] + " 的回复，可在这里修改"
            )
        if p == "incoming" and self.old_phase != current:
            self.draft.setPlainText(r["history"][-1]["body"])
            self.reviewTitle.setText(f"检查上方第 {len(r['history'])} 条发言")
        if p not in ("incoming", "review"):
            self.draft.clear()
        self.old_phase = current
        has = bool(r["history"])
        show_brief = not has and not t and r["kind"] != "local"
        self.brief.setVisible(show_brief)
        if show_brief and changed:
            self.brief.setPlainText(
                "讨论话题\n" + r["topic"] + "\n\n" + "A    " + r["roles"][0] + "\nB    " + r["roles"][1]
            )
        if not show_brief:
            self.brief.clear()
        self.empty.setVisible(not has and not show_brief)
        self.transcript.setVisible(has)
        self.empty.setText(
            "未产生已交付的回复"
            if t
            else "配对并确认后，这里将显示双方的发言。"
            if not r["started"] and r["kind"] != "local"
            else "第一条回复将在这里显示"
        )
        what = (r["id"], len(r["history"]))
        if self.key != what:
            sb = self.transcript.verticalScrollBar()
            tail = changed or sb.value() >= sb.maximum() - 24
            pos = sb.value()
            self.transcript.setHtml(bubbles(r))
            self.key = what

            def position():
                if self.key == what:
                    if tail or p == "incoming":
                        sb.setValue(sb.maximum())
                        self.position_latest()
                    else:
                        sb.setValue(min(pos, sb.maximum()))

            QTimer.singleShot(30, position)
        self.line.setText(
            "可复制最后一条回复，也可导出全部已交付发言。"
            if p == "done"
            else "本机保留对话记录。右上角更多菜单可删除。"
            if t
            else "切换讨论会保留修改。退出程序后，未确认的发言将恢复为原回复。"
            if p == "review"
            else "只有点击「交给本机 Codex」才会送入所选会话。不同意时可直接结束讨论。"
            if p == "incoming"
            else "可正常使用其他会话。请勿在选中的会话中插话。暂停只拦截后续投递。"
        )
