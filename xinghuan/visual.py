"""Compact native controls and vector artwork, no remote assets."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
)

from .team import display_topic

INK = "#182F2A"
GRAY = "#637470"
PINE = "#12624E"
BRIGHT = "#DAF3DF"
MUTED = "#9DBAB0"
PEACH = "#F8E6D8"
RUST = "#A95729"
WHITE = "#FFFFFF"
BG = "#F5F7F4"
LINE = "#DCE4DE"
DARK = "#103B33"
AQUA = "#98E0BC"


def font(px, weight=500):
    f = QFont("Microsoft YaHei UI")
    f.setPixelSize(px)
    f.setWeight(QFont.Weight(weight))
    return f


def pen(color, size=1.65):
    return QPen(
        QColor(color), size, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin
    )


def logo(p, x, y, d):
    p.save()
    p.translate(x, y)
    p.scale(d / 48, d / 48)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#B2F1C4"))
    p.drawRoundedRect(QRectF(1, 2, 33, 28), 10, 10)
    p.drawPolygon(QPolygonF([QPointF(7, 24), QPointF(7, 36), QPointF(18, 28)]))
    p.setBrush(QColor("#F0B686"))
    p.drawRoundedRect(QRectF(15, 15, 32, 27), 10, 10)
    p.drawPolygon(QPolygonF([QPointF(31, 38), QPointF(41, 47), QPointF(41, 37)]))
    path = QPainterPath()
    path.moveTo(17, 30)
    path.quadTo(16, 15, 27, 15)
    path.lineTo(34, 15)
    path.lineTo(34, 20)
    path.quadTo(34, 30, 24, 30)
    path.closeSubpath()
    p.setBrush(QColor("#216655"))
    p.drawPath(path)
    p.setBrush(QColor("#fff6ce"))
    p.drawPolygon(
        QPolygonF(
            [
                QPointF(x, y)
                for x, y in [
                    (25, 16),
                    (26.5, 21),
                    (31, 22.5),
                    (26.5, 24),
                    (25, 29),
                    (23.5, 24),
                    (19, 22.5),
                    (23.5, 21),
                ]
            ]
        )
    )
    p.restore()


def mark(size=64, dark=False, pending=False):
    pic = QPixmap(size, size)
    pic.fill(Qt.GlobalColor.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if dark:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(DARK))
        p.drawRoundedRect(QRectF(0, 0, size, size), size * 0.24, size * 0.24)
        logo(p, size * 0.135, size * 0.135, size * 0.73)
    else:
        logo(p, 0, 0, size)
    if pending:
        p.setPen(pen(DARK, size * 0.045))
        p.setBrush(QColor("#FF834F"))
        p.drawEllipse(QRectF(size * 0.585, size * 0.045, size * 0.365, size * 0.365))
    p.end()
    return pic


def ico(name, c=INK, size=18):
    pic = QPixmap(size * 2, size * 2)
    pic.setDevicePixelRatio(2)
    pic.fill(Qt.GlobalColor.transparent)
    p = QPainter(pic)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size / 24, size / 24)
    p.setPen(pen(c, 1.85))

    def lines(*pts):
        p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in pts]))

    if name == "plus":
        lines((5, 12), (19, 12))
        lines((12, 5), (12, 19))
    elif name == "arrow":
        lines((4, 12), (20, 12))
        lines((13, 5), (20, 12), (13, 19))
    elif name == "swap":
        lines((3, 8), (21, 8), (16, 3))
        lines((21, 16), (3, 16), (8, 21))
    elif name == "down":
        lines((5, 9), (12, 16), (19, 9))
    elif name == "next":
        lines((9, 5), (16, 12), (9, 19))
    elif name == "help":
        p.drawEllipse(QRectF(3, 3, 18, 18))
        lines((9, 9), (10, 7.5), (13.5, 7.5), (15, 9.5), (14, 11.5), (12, 12.5), (12, 13.5))
        lines((12, 16.5), (12, 16.6))
    elif name == "pause":
        lines((8, 5), (8, 19))
        lines((16, 5), (16, 19))
    elif name == "play":
        lines((6, 4), (19, 12), (6, 20), (6, 4))
    elif name == "stop":
        p.drawRoundedRect(QRectF(5, 5, 14, 14), 2, 2)
    elif name == "folder":
        lines((2, 7), (2, 18), (22, 18), (22, 7), (12, 7), (10, 4), (2, 4), (2, 7))
    elif name == "copy":
        p.drawRoundedRect(QRectF(8, 8, 12, 13), 2, 2)
        lines((16, 5), (16, 3), (3, 3), (3, 16), (5, 16))
    elif name == "check":
        lines((4, 12), (10, 18), (20, 6))
    elif name == "save":
        lines((4, 16), (4, 20), (20, 20), (20, 16))
        lines((12, 3), (12, 15))
        lines((7, 10), (12, 15), (17, 10))
    elif name == "join":
        p.drawRoundedRect(QRectF(2.5, 5, 19, 14), 3, 3)
        lines((3.5, 6.5), (12, 13), (20.5, 6.5))
    elif name == "log":
        lines((8, 6), (21, 6))
        lines((8, 12), (21, 12))
        lines((8, 18), (21, 18))
        for y in [6, 12, 18]:
            lines((3, y), (3.4, y))
    elif name == "trash":
        lines((3, 6), (21, 6))
        lines((9, 6), (9, 3), (15, 3), (15, 6))
        lines((6, 7), (7, 21), (17, 21), (18, 7))
        lines((10, 10), (10, 17))
        lines((14, 10), (14, 17))
    elif name == "local":
        p.drawRoundedRect(QRectF(2, 4, 20, 13), 2.5, 2.5)
        lines((12, 17), (12, 21))
        lines((7, 21), (17, 21))
    elif name == "peer":
        p.drawEllipse(QRectF(4, 4, 7, 7))
        lines((2, 19), (2, 17), (5, 14), (10, 14), (13, 17), (13, 19))
        p.drawArc(QRectF(12, 4, 7, 7), -90 * 16, 180 * 16)
        lines((16, 14), (19, 14), (22, 17), (22, 19))
    elif name == "search":
        p.drawEllipse(QRectF(3, 3, 13.5, 13.5))
        lines((15, 15), (21, 21))
    elif name == "more":
        for x in [5, 12, 19]:
            p.drawEllipse(QRectF(x - 0.65, 11.35, 1.3, 1.3))
    p.end()
    return QIcon(pic)


def box(parent=None, vertical=True, pad=0, gap=0):
    l = (QVBoxLayout if vertical else QHBoxLayout)(parent)
    l.setContentsMargins(*((pad,) * 4 if isinstance(pad, int) else pad))
    l.setSpacing(gap)
    return l


def row(parent=None, pad=0, gap=8):
    return box(parent, False, pad, gap)


def panel(name="card"):
    w = QFrame()
    w.setObjectName(name)
    return w


def label(t, px=14, color=INK, weight=400, wrap=False):
    w = QLabel(t)
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setStyleSheet(f"color:{color}; background:transparent; border:none;")
    w.setFont(font(px, weight))
    w.setWordWrap(wrap)
    if wrap:
        w.setMinimumWidth(10)
    return w


def btn(text, fn=None, kind="plain", icon=None, c=None, h=39):
    b = QPushButton(text)
    b.setObjectName(kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setMinimumHeight(h)
    b.setFont(font(14, 600))
    b.setAutoDefault(False)
    if icon:
        b.setIcon(ico(icon, c or (WHITE if kind == "primary" else BRIGHT if kind == "side" else PINE)))
        b.setIconSize(QSize(18, 18))
    if fn:
        b.clicked.connect(lambda _=False: fn())
    return b


def scroll(widget):
    area = QScrollArea()
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


def avatar(p, x, y, side, d=38):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#DBEFE6" if side == "A" else PEACH))
    p.drawRoundedRect(QRectF(x, y, d, d), d * 0.35, d * 0.35)
    p.setFont(font(int(d * 0.48), 700))
    p.setPen(QColor(PINE if side == "A" else RUST))
    p.drawText(QRectF(x, y, d, d), Qt.AlignmentFlag.AlignCenter, side)


class Seat(QAbstractButton):
    def __init__(self, side):
        super().__init__()
        self.side = side
        self.choice = None
        self.team = False
        self.setFixedHeight(66)
        self.setMinimumWidth(155)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clear()

    def clear(self):
        self.choose(None)

    def choose(self, choice):
        self.choice = choice
        self.setToolTip((choice["title"] + "\n" + choice["id"]) if choice else "")
        self.setAccessibleName(
            ("我的 Codex " if self.team else f"会话 {self.side} ")
            + (choice["title"] if choice else "选择会话")
        )
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.underMouse() or self.hasFocus()
        p.setPen(pen(PINE if active else LINE, 1.25))
        p.setBrush(QColor("#F6FCF8" if active else WHITE))
        p.drawRoundedRect(QRectF(0.7, 0.7, self.width() - 1.4, self.height() - 1.4), 11, 11)
        avatar(p, 14, 13, self.side, 40)
        t = self.choice
        heading = t["title"] if t else "选择我的 Codex 会话" if self.team else "选择会话 " + self.side
        sub = (
            ("我的会话  ·  " if self.team else "ID  ·  ") + t["id"][-12:]
            if t
            else "需要一条已完成首轮的会话"
        )
        w = self.width() - 102
        for tx, py, ft, clr in [(heading, 10, font(15, 600), INK), (sub, 34, font(12), GRAY)]:
            p.setFont(ft)
            p.setPen(QColor(clr))
            p.drawText(
                QRect(66, py, w, 22),
                Qt.AlignmentFlag.AlignVCenter,
                QFontMetrics(ft).elidedText(tx, Qt.TextElideMode.ElideRight, w),
            )
        ico("next", GRAY).paint(p, self.width() - 29, 24, 17, 17)
        p.end()


def terminal(r):
    return r["phase"] in ("done", "stopped", "expired")


def state_name(r):
    if r["cancel_pending"]:
        return "撤销同步中"
    if r["paused"]:
        return "已暂停"
    if r["note"]:
        return "重连中"
    return {
        "offer": "生成邀请",
        "invited": "等候加入",
        "joining": "请求配对",
        "joined": "等候确认",
        "confirm": "核对身份",
        "acknowledging": "正在确认",
        "confirming": "等候回执",
        "authorizing": "正在配对",
        "ready": "进行中",
        "waiting": "正在回复",
        "review": "待确认",
        "incoming": "待接收",
        "deliver": "转发中",
        "done": "已完成",
        "stopped": "已结束",
        "expired": "已到期",
    }.get(r["phase"], "准备中")


class HistoryDelegate(QStyledItemDelegate):
    def sizeHint(self, opt, index):
        return QSize(180, 70)

    def paint(self, p, opt, index):
        data = index.data(Qt.ItemDataRole.UserRole)
        if not data:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = opt.rect.adjusted(0, 1, -2, -3)
        selected = opt.state & QStyle.StateFlag.State_Selected
        if selected or opt.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor("#275548" if selected else "#1C493E"))
            p.drawRoundedRect(rect, 10, 10)
        x = rect.left() + 13
        y = rect.top()
        p.setPen(QColor("#F8FFF9"))
        f = font(14, 500)
        p.setFont(f)
        txt = QFontMetrics(f).elidedText(
            " ".join(display_topic(data).split()), Qt.TextElideMode.ElideRight, rect.width() - 24
        )
        p.drawText(x, y + 25, txt)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(
            QColor(
                MUTED
                if terminal(data)
                else "#EAC49E"
                if data["paused"] or data["phase"] in ("confirm", "incoming", "review")
                else AQUA
            )
        )
        p.drawEllipse(QRectF(x, y + 41, 6, 6))
        p.setPen(QColor("#C4DBD2"))
        p.setFont(font(12))
        p.drawText(x + 13, y + 49, state_name(data))
        desc = (
            "本机" if data["kind"] == "local" else "同事"
        ) + f"  ·  {len(data['history'])}/{data['limit']}"
        p.drawText(
            QRect(x, y + 31, rect.width() - 26, 26),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            desc,
        )
        p.restore()


STYLE = """
QMainWindow, QDialog, QWidget#page {background:#F5F7F4;}
QFrame#sideBar {background:#103B33; border:0;}
QFrame#card {background:#FFFFFF; border:1px solid #DFE6E0; border-radius:15px;}
QFrame#peer {background:#FCFDFB; border:1px dashed #AABFB3; border-radius:11px;}
QLineEdit#alias {background:transparent;padding:0;border:none;font-size:14px;}
QPushButton#chip {border:1px solid #D2E6DA; border-radius:8px; background:#F1F8F3; color:#25644D; padding:2px 10px; font-size:13px;}
QPushButton#chip:hover {background:#DBF1E1;border-color:#98BDA4;}
QPushButton#pending {color:#FFDAAA; background:transparent; border:none; padding:0px; font-size:12px;}
QPushButton#pending:hover {color:white;}
QPushButton#side:checked {background:#B6EFC7; color:#133D32; border-color:#B6EFC7;}
QFrame#hint {background:#E7F3EB; border:none; border-radius:11px;}
QFrame#notice {background:#FFF2E4; border:1px solid #F4DABF; border-radius:10px;}
QFrame#tabs {background:#E5EBE6; border:none; border-radius:10px;}
QFrame#foot {background:#FFFFFF; border:0; border-top:1px solid #DFE6E0;}
QLabel {color:#182F2A;}
QPushButton {padding:3px 14px; color:#1B483E; background:#FFFFFF; border:1px solid #D6E1DB; border-radius:9px;}
QPushButton:hover {background:#F0F8F3; border-color:#8FBAA9;}
QPushButton:focus {border-color:#3C9F7A;}
QPushButton#nudge {padding:0px;background:#F3F7F4;border:1px solid #DEE8E1;}
QPushButton#nudge:hover {background:#E3F3E8;border-color:#92C3AC;}
QPushButton#primary {background:#156750;color:#FFFFFF;border:1px solid #156750;}
QPushButton#primary:hover {background:#0D5641;}
QPushButton#add {background:#B6EFC7; color:#133D32; border:0;}
QPushButton#add:hover {background:#CEF6D7;}
QPushButton#side {background:#164339; color:#DFF4E9; border:1px solid #386055;}
QPushButton#side:hover {background:#235348;}
QPushButton#link {background:transparent; color:#16654F; border:none; padding:2px 7px;}
QPushButton#link:hover {background:#E4F0E9;}
QPushButton#danger {color:#A64431;}
QPushButton#tab {background:transparent; border:0; color:#52665D; padding:3px 9px;}
QPushButton#tab:checked {color:#135840; background:white; border-radius:7px;}
QPushButton#tab:hover:!checked {background:#EEF3F0;}
QPushButton#primary:disabled,QPushButton:disabled {background:#EBEFEB; color:#97A39F; border:1px solid #E4EAE5;}
QLineEdit,QPlainTextEdit,QSpinBox,QComboBox,QTextEdit {background:#FFFFFF; color:#1B342D; border:1px solid #D9E2DD; border-radius:8px; padding:7px 10px; selection-background-color:#CEECDD; selection-color:#123D32;}
QLineEdit:focus,QPlainTextEdit:focus,QComboBox:focus,QSpinBox:focus {border-color:#368767;}
QLineEdit:read-only {background:#EFF4F1;}
QComboBox {padding-right:18px;}
QComboBox::drop-down {border:0px; width:22px;}
QComboBox QAbstractItemView {background:white; color:#1B342D; selection-background-color:#CFE8D9; selection-color:#154835;}
QSpinBox {padding:4px 5px;}
QCheckBox {color:#28463D; spacing:8px;}
QCheckBox::indicator {width:17px; height:17px;}
QScrollArea,QScrollArea>QWidget>QWidget {background:transparent; border:none;}
QScrollBar:vertical {width:8px;background:transparent; margin:0;}
QScrollBar::handle:vertical {min-height:30px; border-radius:4px;background:#BDCEC5;}
QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical {height:0;}
QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical {background:transparent;}
QListWidget {border:none;outline:0;background:transparent;}
QListWidget#picker {border:1px solid #DFE6E0;border-radius:11px;background:white;}
QListWidget#picker::item {color:#26483D; padding:9px; border-bottom:1px solid #EDF1EE;}
QListWidget#picker::item:selected {background:#D9F0E2; color:#154939;}
QListWidget#picker::item:hover:!selected {background:#F0F6F2;}
QToolTip {background:#173D33; color:#FFFFFF; padding:6px;border:0;}
QMenu {background:white; color:#18392D; padding:6px; border:1px solid #D9E2DD;}
QMenu::item {padding:7px 18px;}
QMenu::item:selected {background:#E4F2E8;}
QMessageBox {background:#FFFFFF;}
"""
