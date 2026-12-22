"""Net Merger desktop app."""
import atexit
import collections
import socket
import sys
import threading
import time

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (QAction, QColor, QFont, QIcon, QIntValidator, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QLineEdit, QMenu, QMessageBox,
                             QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget)

import engine as core

WIFI, MOBILE, GOOD, WARN, IDLE = "#4da3ff", "#ffb454", "#45d483", "#ff6b6b", "#66707f"
STATES = {"missing": "Not connected", "checking": "Checking...", "ok": "Connected",
          "login": "Needs login page", "down": "No internet"}
SAMPLE = 0.25
POINTS = 120

STYLE = """
QWidget { color: #eef1f5; font-family: 'Segoe UI'; font-size: 13px; }
QLabel#muted { color: #8b94a3; font-size: 12px; }
QLabel#status { font-size: 13px; font-weight: 600; }
QLabel#big { font-size: 40px; font-weight: 600; }
QLabel#name { font-weight: 600; }
QLabel#speed { font-size: 15px; font-weight: 600; }
QCheckBox { color: #b4bcc8; font-size: 12px; spacing: 7px; }
QCheckBox::indicator { width: 14px; height: 14px; border-radius: 4px; border: 1px solid #3a4250; background: #232831; }
QCheckBox::indicator:checked { background: #45d483; border-color: #45d483; }
QLineEdit { background: #232831; border: 1px solid #2f3641; border-radius: 6px; padding: 3px 7px; }
QLineEdit:focus { border-color: #4da3ff; }
QPushButton#flat { background: transparent; border: none; color: #8b94a3; font-size: 15px; border-radius: 6px; }
QPushButton#flat:hover { background: #2a303a; color: #ffffff; }
QPushButton#fix { background: #2b2417; border: 1px solid #57441f; border-radius: 8px; color: #ffcf8a;
                  padding: 8px; font-size: 12px; }
QPushButton#fix:hover { background: #372d1b; }
QPushButton#main { border: none; border-radius: 10px; padding: 11px; font-size: 14px; font-weight: 600; }
QPushButton#main[on="false"] { background: #45d483; color: #0b1a11; }
QPushButton#main[on="false"]:hover { background: #5be096; }
QPushButton#main[on="true"] { background: #262c35; color: #eef1f5; }
QPushButton#main[on="true"]:hover { background: #303743; }
QPushButton#main:disabled { background: #22272f; color: #66707f; }
"""


def speed(mbps):
    if mbps >= 100:
        return f"{mbps:.0f} Mbps"
    if mbps >= 1:
        return f"{mbps:.1f} Mbps"
    return f"{mbps * 1000:.0f} Kbps"


def make_icon():
    pixmap = QPixmap(256, 256)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#171b21"))
    p.drawRoundedRect(QRectF(8, 8, 240, 240), 56, 56)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for color, y in ((WIFI, 72), (MOBILE, 184)):
        path = QPainterPath(QPointF(52, y))
        path.cubicTo(QPointF(120, y), QPointF(110, 128), QPointF(150, 128))
        p.setPen(QPen(QColor(color), 24, cap=Qt.PenCapStyle.RoundCap))
        p.drawPath(path)
    p.setPen(QPen(QColor(GOOD), 30, cap=Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(150, 128), QPointF(204, 128))
    p.end()
    return QIcon(pixmap)


class Graph(QWidget):
    def __init__(self):
        super().__init__()
        self.setFixedHeight(120)
        self.samples = collections.deque([(0.0, 0.0)] * (POINTS + 3), maxlen=POINTS + 3)
        self.stamp = time.monotonic()
        self.top = 1.0

    def push(self, wifi, mobile):
        self.samples.append((wifi, mobile))
        self.stamp = time.monotonic()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 10, 10)
        p.setClipPath(clip)
        p.fillRect(self.rect(), QColor("#12151a"))
        p.setPen(QPen(QColor("#1e232b"), 1))
        for n in (1, 2, 3):
            p.drawLine(0, h * n // 4, w, h * n // 4)

        target = max(1.0, max(a + b for a, b in self.samples) * 1.2)
        self.top += (target - self.top) * 0.08
        step = w / POINTS
        slide = min(1.0, (time.monotonic() - self.stamp) / SAMPLE) * step

        def curve(values):
            points = [QPointF((i - 1) * step - slide, h - 2 - v / self.top * (h - 6))
                      for i, v in enumerate(values)]
            path = QPainterPath(points[0])
            for a, b in zip(points, points[1:]):
                middle = (a.x() + b.x()) / 2
                path.cubicTo(QPointF(middle, a.y()), QPointF(middle, b.y()), b)
            return path

        for values, color in (([a + b for a, b in self.samples], MOBILE), ([a for a, _ in self.samples], WIFI)):
            path = curve(values)
            area = QPainterPath(path)
            area.lineTo(w + 3 * step, h)
            area.lineTo(-2 * step, h)
            area.closeSubpath()
            fill = QLinearGradient(0, 0, 0, h)
            strong, weak = QColor(color), QColor(color)
            strong.setAlpha(120)
            weak.setAlpha(20)
            fill.setColorAt(0, strong)
            fill.setColorAt(1, weak)
            p.fillPath(area, QColor("#12151a"))  # stops the two colours mixing
            p.fillPath(area, fill)
            p.setPen(QPen(QColor(color), 2))
            p.drawPath(path)


class Row(QWidget):
    def __init__(self, title, color):
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        dot = QLabel()
        dot.setFixedSize(10, 10)
        dot.setStyleSheet(f"background: {color}; border-radius: 5px;")
        layout.addWidget(dot)
        text = QVBoxLayout()
        text.setSpacing(0)
        name = QLabel(title, objectName="name")
        self.state = QLabel(objectName="muted")
        text.addWidget(name)
        text.addWidget(self.state)
        layout.addLayout(text, 1)
        numbers = QVBoxLayout()
        numbers.setSpacing(0)
        self.down = QLabel(objectName="speed", alignment=Qt.AlignmentFlag.AlignRight)
        self.up = QLabel(objectName="muted", alignment=Qt.AlignmentFlag.AlignRight)
        numbers.addWidget(self.down)
        numbers.addWidget(self.up)
        layout.addLayout(numbers)


class Window(QWidget):
    failed = pyqtSignal(str)

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.working = False
        self.quitting = False
        self.was_running = False
        self.shown = {line: [0.0, 0.0] for line in engine.lines}
        self.setWindowTitle("Net Merger")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
                            | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(360)
        self.setStyleSheet(STYLE)
        self.failed.connect(lambda text: QMessageBox.warning(self, "Net Merger", text))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 18)
        layout.setSpacing(12)

        header = QHBoxLayout()
        self.status = QLabel(objectName="status")
        header.addWidget(self.status, 1)
        for text, action in (("–", self.showMinimized), ("✕", self.close)):
            button = QPushButton(text, objectName="flat")
            button.setFixedSize(28, 28)
            button.clicked.connect(action)
            header.addWidget(button)
        layout.addLayout(header)

        total = QVBoxLayout()
        total.setSpacing(0)
        self.big = QLabel(objectName="big")
        self.total_up = QLabel(objectName="muted")
        total.addWidget(self.big)
        total.addWidget(self.total_up)
        layout.addLayout(total)

        self.graph = Graph()
        layout.addWidget(self.graph)
        self.rows = {engine.wifi: Row("Wi-Fi", WIFI), engine.mobile: Row("Mobile (USB)", MOBILE)}
        for row in self.rows.values():
            layout.addWidget(row)

        self.fix = QPushButton("One-time setup: let Windows keep both connections", objectName="fix")
        self.fix.setToolTip("Asks for admin permission. Stops Windows dropping Wi-Fi while your phone is tethered,\nand makes other apps use Wi-Fi first.")
        self.fix.clicked.connect(lambda: core.allow_both(engine.wifi.index))
        layout.addWidget(self.fix)

        footer = QHBoxLayout()
        self.usage = QLabel(objectName="muted")
        footer.addWidget(self.usage, 1)
        footer.addWidget(QLabel("Daily limit (MB)", objectName="muted"))
        self.limit = QLineEdit(str(engine.config["mobile_limit_mb"]), alignment=Qt.AlignmentFlag.AlignRight)
        self.limit.setValidator(QIntValidator(0, 9_999_999))
        self.limit.setFixedWidth(70)
        self.limit.editingFinished.connect(self.save_limit)
        footer.addWidget(self.limit)
        layout.addLayout(footer)

        options = QHBoxLayout()
        self.auto = QCheckBox("Merge automatically", checked=engine.config["auto_merge"])
        self.auto.toggled.connect(self.save_auto)
        options.addWidget(self.auto, 1)
        self.startup = QCheckBox("Open with Windows", checked=core.starts_with_windows())
        self.startup.setEnabled(getattr(sys, "frozen", False))
        self.startup.toggled.connect(
            lambda on: core.set_start_with_windows(f'"{sys.executable}" --background' if on else None))
        options.addWidget(self.startup)
        layout.addLayout(options)

        self.button = QPushButton(objectName="main")
        self.button.clicked.connect(self.toggle)
        layout.addWidget(self.button)

        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        menu = QMenu()
        for text, action in (("Show", self.bring_back), ("Start / Stop", self.toggle), ("Quit", self.quit)):
            item = QAction(text, menu)
            item.triggered.connect(action)
            menu.addAction(item)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: reason == QSystemTrayIcon.ActivationReason.Trigger and self.bring_back())
        self.tray.show()

        self.refresh()
        self.sampler = QTimer(self, interval=int(SAMPLE * 1000), timeout=self.sample)
        self.sampler.setTimerType(Qt.TimerType.PreciseTimer)
        self.sampler.start()
        self.frames = QTimer(self, interval=16, timeout=self.frame)
        self.frames.setTimerType(Qt.TimerType.PreciseTimer)
        self.frames.start()
        self.setFocus()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor("#2a303a"), 1))
        p.setBrush(QColor("#171b21"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 16, 16)

    def mousePressEvent(self, event):
        self.setFocus()
        if event.button() == Qt.MouseButton.LeftButton:
            self.windowHandle().startSystemMove()

    def bring_back(self):
        self.showNormal()
        self.activateWindow()

    def save_limit(self):
        value = int(self.limit.text() or self.engine.config["mobile_limit_mb"])
        self.limit.setText(str(value))
        if value != self.engine.config["mobile_limit_mb"]:
            self.engine.config["mobile_limit_mb"] = value
            core.save_json(core.CONFIG_FILE, self.engine.config)

    def save_auto(self, on):
        self.engine.config["auto_merge"] = on
        core.save_json(core.CONFIG_FILE, self.engine.config)

    def toggle(self):
        if not self.working:
            self.working = True
            self.refresh()
            threading.Thread(target=self._toggle, daemon=True).start()

    def _toggle(self):
        # Runs off the UI thread so the animation never stalls.
        try:
            if self.engine.running:
                self.engine.paused = True
                self.engine.call(self.engine.standby())
            else:
                self.engine.paused = False
                self.engine.call(self.engine.merge())
        except Exception as exc:
            self.failed.emit(f"Could not change the connection: {exc}")
        finally:
            self.working = False

    def frame(self):
        if self.isMinimized() or not self.isVisible():
            return
        for line, shown in self.shown.items():
            shown[0] += (line.rate_down - shown[0]) * 0.12
            shown[1] += (line.rate_up - shown[1]) * 0.12
        self.graph.update()

    def sample(self):
        self.graph.push(self.engine.wifi.rate_down, self.engine.mobile.rate_down)
        self.refresh()

    def refresh(self):
        engine, wifi, mobile = self.engine, self.engine.wifi, self.engine.mobile
        limited = engine.over_limit()
        ready = [line for line in engine.lines if line.state == "ok" and not (line is mobile and limited)]
        if self.working:
            text, color = "Working...", MOBILE
        elif not engine.running:
            if not engine.config["auto_merge"] or engine.paused:
                text = "Stopped"
            elif limited:
                text = "Paused, daily limit reached"
            elif not mobile.ip:
                text = "Waiting for your phone"
            elif not wifi.ip:
                text = "Waiting for Wi-Fi"
            else:
                text = "Getting ready..."
            color = IDLE
        elif engine.testing:
            text, color = "Measuring your lines...", MOBILE
        elif len(ready) == 2:
            text, color = "Merging", GOOD
        elif ready:
            text, color = "Only Wi-Fi available" if ready[0] is wifi else "Only mobile available", MOBILE
        else:
            text, color = "No internet", WARN
        self.status.setText(f'<span style="color:{color}">●</span>&nbsp; {text}')

        if engine.running != self.was_running:
            self.was_running = engine.running
            if not self.isVisible():
                self.tray.showMessage("Net Merger", "Merging Wi-Fi and mobile data" if engine.running
                                      else "Merging paused", QApplication.windowIcon(), 3000)

        for line, row in self.rows.items():
            down, up = self.shown[line]
            state = STATES[line.state]
            if line is mobile and limited and line.ip:
                state = "Daily limit reached"
            elif line.state == "ok" and line.tested:
                state = f"Connected, tested at {line.mbps:.0f} Mbps"
            row.state.setText(state)
            row.down.setText(f"↓ {speed(down)}" if line.ip else "–")
            row.up.setText(f"↑ {speed(up)}" if line.ip else "")
        self.big.setText(speed(sum(s[0] for s in self.shown.values())))
        self.total_up.setText(f"Combined download, ↑ {speed(sum(s[1] for s in self.shown.values()))}")
        self.usage.setText(f"Mobile today: {engine.mobile_bytes / 1e6:.0f} MB")

        show_fix = bool(wifi.ip) and (not core.windows_allows_both() or bool(mobile.ip and mobile.metric <= wifi.metric))
        if show_fix == self.fix.isHidden():
            self.fix.setVisible(show_fix)
            self.layout().activate()
            self.setFixedHeight(self.sizeHint().height())
        self.button.setEnabled(not self.working)
        self.button.setText("Stop" if engine.running else "Start merging")
        if self.button.property("on") != engine.running:
            self.button.setProperty("on", engine.running)
            self.button.style().polish(self.button)

    def quit(self):
        self.quitting = True
        self.close()

    def closeEvent(self, event):
        if not self.quitting:
            event.ignore()
            self.hide()
            self.tray.showMessage("Net Merger", "Still running here. Right-click the icon to quit.",
                                  QApplication.windowIcon(), 3000)
            return
        self.tray.hide()
        self.engine.config["auto_merge"], saved = False, self.engine.config["auto_merge"]
        core.restore_proxy()
        try:
            self.engine.call(self.engine.stop(), 5)
        except Exception:
            pass
        core.restore_proxy()
        self.engine.config["auto_merge"] = saved
        event.accept()
        QApplication.quit()


def main():
    if "--restore" in sys.argv:
        core.restore_proxy()
        return
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(make_icon())
    app.setFont(QFont("Segoe UI"))
    config = {**core.DEFAULTS, **core.load_json(core.CONFIG_FILE, {})}
    lock = socket.socket()
    lock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        lock.bind(("127.0.0.1", config["port"] + 1))
    except OSError:
        QMessageBox.information(None, "Net Merger", "Net Merger is already running.")
        return
    core.restore_proxy()  # undo leftovers if the last run crashed
    atexit.register(core.restore_proxy)
    app.commitDataRequest.connect(lambda _manager: core.restore_proxy())
    core.save_json(core.CONFIG_FILE, config)
    engine = core.Engine(config)
    engine.start_thread()
    window = Window(engine)
    area = app.primaryScreen().availableGeometry()
    window.adjustSize()
    window.move(area.right() - window.width() - 24, area.top() + 24)
    if "--background" not in sys.argv:
        window.show()
    app.exec()
    lock.close()


if __name__ == "__main__":
    main()
