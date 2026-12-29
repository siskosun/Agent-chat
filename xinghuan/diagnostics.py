"""Read-only packaged smoke check; no invitation, queue write, tray, or user DB."""

import sys


def run():
    from nacl.public import Box, PrivateKey
    from PySide6.QtGui import QFontMetrics
    from PySide6.QtWidgets import QApplication

    from .codex import Codex
    from .compose import Compose
    from .conversation import RoomView
    from .mail import b64, raw
    from .vault import protect
    from .window import theme

    app = QApplication([sys.argv[0]])
    theme(app)
    try:
        ui = Compose(None)
        room = RoomView(None)
        ui.resize(810, 660)
        if ui.grab().isNull() or room.grab().isNull() or not QFontMetrics(app.font()).inFont("茶"):
            return 11
        if protect(protect(b"check"), True) != b"check":
            return 12
        a, b = PrivateKey.generate(), PrivateKey.generate()
        blob = Box(a, b.public_key).encrypt(b"hello")
        if Box(b, a.public_key).decrypt(raw(b64(blob))) != b"hello":
            return 13
    except Exception:  # noqa: BLE001 - return only a stage code, no account or path details
        return 14
    c = Codex()
    try:
        c.diagnose()
        if not isinstance(c.threads()["rows"], list):
            return 16
    except Exception:  # noqa: BLE001 - return only a stage code, no account or path details
        return 15
    finally:
        c.close()
    return 0
