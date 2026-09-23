"""The window: a service list on the left, that service's live terminal on the right."""
from __future__ import annotations

import os
import webbrowser
from pathlib import Path

from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap,
    QPolygon, QTextOption,
)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget,
    QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QSplitter, QStackedWidget, QSystemTrayIcon, QTextEdit, QVBoxLayout, QWidget,
)

from . import autostart, runner as rn
from .ansi import AnsiRenderer
from .config import CONFIG_PATH, DATA_DIR, LOG_DIR, Config, make_id
from .dialogs import ServiceDialog
from .runner import ServiceRunner

STATE_COLOUR = {
    rn.STOPPED: "#6b727d",
    rn.STARTING: "#e5c07b",
    rn.RUNNING: "#98c379",
    rn.STOPPING: "#e5c07b",
    rn.CRASHED: "#e06c75",
    rn.ADOPTED: "#61afef",
}
STATE_LABEL = {
    rn.STOPPED: "Stopped",
    rn.STARTING: "Starting",
    rn.RUNNING: "Running",
    rn.STOPPING: "Stopping",
    rn.CRASHED: "Exited",
    rn.ADOPTED: "Adopted",
}


APP_USER_MODEL_ID = "Luis.MicroTerminalManager"


def draw_icon(size: int = 64, colour: str = "#98c379") -> QPixmap:
    """The `>_` mark, drawn at any size so it stays crisp instead of upscaled."""
    scale = size / 64
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor("#1e2127"))
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(2 * scale, 2 * scale, 60 * scale, 60 * scale, 14 * scale, 14 * scale)
    painter.setPen(QPen(QColor(colour), max(1.0, 6 * scale),
                        Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    painter.drawPolyline(QPolygon([
        QPoint(round(17 * scale), round(21 * scale)),
        QPoint(round(30 * scale), round(32 * scale)),
        QPoint(round(17 * scale), round(43 * scale)),
    ]))
    painter.drawLine(round(35 * scale), round(43 * scale),
                     round(48 * scale), round(43 * scale))
    painter.end()
    return pixmap


def app_icon(colour: str = "#98c379") -> QIcon:
    """Drawn rather than shipped, so there is no asset file to lose.

    Carries every size Windows asks for -- 16px for the title bar, 32/48 for the
    taskbar and Alt-Tab, 256 for large views -- each rendered at its own size.
    """
    icon = QIcon()
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        icon.addPixmap(draw_icon(size, colour))
    return icon


def icon_file() -> Path:
    """Write the icon to a real .ico, for the Startup shortcut to point at.

    A shortcut cannot use an in-memory QIcon, so without this the Startup entry
    inherits pythonw.exe's Python logo.
    """
    path = DATA_DIR / "microterminal.ico"
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        draw_icon(256).save(str(path), "ICO")
    except Exception:
        pass
    return path


def claim_taskbar_identity() -> None:
    """Tell Windows this process is its own app, not 'Python'.

    Without an explicit AppUserModelID the shell attributes the window to the
    host interpreter, so the taskbar button shows pythonw.exe's icon and groups
    with any other Python window regardless of what setWindowIcon says.
    """
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def dot(colour: str, size: int = 12) -> QPixmap:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setBrush(QColor(colour))
    painter.setPen(Qt.NoPen)
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return pixmap


class ElidedLabel(QLabel):
    """A label that truncates with an ellipsis instead of stretching its card."""

    def __init__(self, text: str = ""):
        super().__init__()
        self._full = text
        # Expanding + a zero-width hint: the label fills whatever the card
        # offers without its full text dictating how wide the card must be.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        super().setText(text)

    def sizeHint(self):  # noqa: N802 - Qt naming
        return QSize(0, super().sizeHint().height())

    def minimumSizeHint(self):  # noqa: N802 - Qt naming
        return QSize(0, super().minimumSizeHint().height())

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = text
        self._apply()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        width = self.width()
        if width <= 1:  # not laid out yet - never blank the card
            super().setText(self._full)
            self.setToolTip("")
            return
        shown = QFontMetrics(self.font()).elidedText(self._full, Qt.ElideRight, width)
        if not shown and self._full:  # too narrow to elide into; show it anyway
            shown = self._full
        super().setText(shown)
        # Only worth a tooltip when something is actually hidden.
        self.setToolTip(self._full if shown != self._full else "")


class ServiceRow(QWidget):
    """One service as a rounded card, matching the toolbar buttons."""

    def __init__(self, service):
        super().__init__()
        # Transparent outer wrapper; the margins here are the gaps between cards.
        outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 4, 8, 4)
        outer.setSpacing(0)

        self.card = QFrame()
        self.card.setObjectName("serviceCard")
        self.card.setAttribute(Qt.WA_StyledBackground, True)
        outer.addWidget(self.card)

        layout = QHBoxLayout(self.card)
        layout.setContentsMargins(11, 8, 11, 8)
        layout.setSpacing(10)

        self.dot = QLabel()
        self.dot.setPixmap(dot(STATE_COLOUR[rn.STOPPED]))
        self.dot.setFixedWidth(12)

        text = QVBoxLayout()
        text.setSpacing(2)
        self.name = ElidedLabel(service.name)
        self.name.setObjectName("cardName")
        self.status = ElidedLabel("Stopped")
        self.status.setObjectName("cardStatus")
        text.addWidget(self.name)
        text.addWidget(self.status)

        layout.addWidget(self.dot)
        # The text column takes the stretch. A trailing addStretch() would claim
        # the space instead and starve the zero-hint eliding labels to nothing.
        layout.addLayout(text, 1)

    def update_state(self, state: str, detail: str = "") -> None:
        self.dot.setPixmap(dot(STATE_COLOUR.get(state, "#6b727d")))
        label = STATE_LABEL.get(state, state)
        self.status.setText(f"{label} · {detail}" if detail else label)

    def set_selected(self, selected: bool) -> None:
        """QListWidget's own highlight is disabled, so the card carries it."""
        self.card.setProperty("selected", "true" if selected else "false")
        self.card.style().unpolish(self.card)
        self.card.style().polish(self.card)


class MainWindow(QMainWindow):
    def __init__(self, config: Config):
        super().__init__()
        self.config = config
        self.runners: dict[str, ServiceRunner] = {}
        self.rows: dict[str, ServiceRow] = {}
        self.renderers: dict[str, AnsiRenderer] = {}
        self._really_quit = False

        self.setWindowTitle("MicroTerminal Manager")
        self.setWindowIcon(app_icon())
        self.resize(1100, 660)
        self._build_ui()
        self._build_tray()
        self._build_menu()

        for service in config.services:
            self._add_service(service)
        self._rebuild_tray_menu()  # once, after every runner exists

        self.list.setCurrentRow(0)
        QTimer.singleShot(400, self._start_autostart_services)

        self._clock = QTimer(self)
        self._clock.setInterval(5000)
        self._clock.timeout.connect(self._refresh_rows)
        self._clock.start()

    # ------------------------------------------------------------------ layout
    def _build_ui(self) -> None:
        self.setStyleSheet("""
            QMainWindow, QWidget { background:#181b20; }

            /* The list draws nothing itself -- each row's card is the visual. */
            QListWidget { background:transparent; border:none; outline:none; }
            QListWidget::item { border:none; background:transparent; }
            QListWidget::item:selected { background:transparent; }
            QListWidget::item:hover { background:transparent; }

            QFrame#serviceCard {
                background:#23272e;
                border:1px solid #31363f;
                border-radius:8px;
            }
            QFrame#serviceCard:hover { background:#2c313a; border-color:#454c58; }
            QFrame#serviceCard[selected="true"] {
                background:#2f3540;
                border:1px solid #6a7482;
            }
            QLabel#cardName   { color:#e6e9ef; font-size:13px; font-weight:600;
                                background:transparent; }
            QLabel#cardStatus { color:#8b93a1; font-size:11px; background:transparent; }
            QLabel#paneHeader {
                color:#7f8794; font-size:11px; font-weight:600;
                letter-spacing:1px;
                /* 20px left = card margin (8) + border (1) + card padding (11),
                   so the header sits flush with the status dots below it. */
                padding:13px 14px 7px 20px;
                background:transparent;
            }
            QScrollBar:vertical {
                background:transparent; width:9px; margin:0;
            }
            QScrollBar::handle:vertical {
                background:#3a4048; border-radius:4px; min-height:26px;
            }
            QScrollBar::handle:vertical:hover { background:#4a515c; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background:transparent;
            }

            QPushButton {
                background:#2c313a; color:#d6dae2; border:1px solid #3a4048;
                border-radius:5px; padding:6px 13px; font-size:12px;
            }
            QPushButton:hover { background:#353b45; }
            QPushButton:disabled { color:#5c6370; background:#22262c; }
            QCheckBox { color:#9aa3b2; font-size:12px; }
            QLabel#hint { color:#7f8794; font-size:11px; }
            QStatusBar { color:#8b93a1; }
        """)

        splitter = QSplitter(Qt.Horizontal)

        left = QWidget()
        left.setObjectName("leftPane")
        left.setFixedWidth(262)
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)

        header = QLabel("SERVICES LIST")
        header.setObjectName("paneHeader")
        left_layout.addWidget(header)

        self.list = QListWidget()
        self.list.setSpacing(0)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setFrameShape(QFrame.NoFrame)
        self.list.currentRowChanged.connect(self._on_row_changed)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._service_context_menu)
        left_layout.addWidget(self.list, 1)

        tools = QHBoxLayout()
        tools.setContentsMargins(6, 6, 6, 6)
        tools.setSpacing(6)
        self.btn_add = QPushButton("＋ Add")
        self.btn_add.setToolTip("Add a service (an .exe, .bat, .py, .sh…)")
        self.btn_add.clicked.connect(self.add_service)
        self.btn_edit = QPushButton("Edit")
        self.btn_edit.clicked.connect(self.edit_service)
        self.btn_remove = QPushButton("Remove")
        self.btn_remove.clicked.connect(self.remove_service)
        for button in (self.btn_add, self.btn_edit, self.btn_remove):
            tools.addWidget(button)
        left_layout.addLayout(tools)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(10, 8, 10, 8)
        right_layout.setSpacing(8)

        bar = QHBoxLayout()
        bar.setSpacing(7)
        self.btn_start = QPushButton("Start")
        self.btn_stop = QPushButton("Stop")
        self.btn_restart = QPushButton("Restart")
        self.btn_open = QPushButton("Open in browser")
        # Deliberately not "Start with Windows" -- that reads as the app-level
        # setting in the Manager menu, and confusing the two silently changes
        # which services come up at login.
        self.chk_autostart = QCheckBox("Auto-start this service")
        self.chk_autostart.setToolTip(
            "Start this service automatically whenever MicroTerminal starts.\n"
            "Whether MicroTerminal itself starts at login is set in the Manager menu."
        )
        self.btn_clear = QPushButton("Clear")

        self.btn_start.clicked.connect(lambda: self._current_runner().start())
        self.btn_stop.clicked.connect(self._stop_clicked)
        self.btn_restart.clicked.connect(lambda: self._current_runner().request_restart())
        self.btn_open.clicked.connect(self._open_url)
        self.btn_clear.clicked.connect(self._clear_log)
        self.chk_autostart.toggled.connect(self._toggle_service_autostart)

        for widget in (self.btn_start, self.btn_stop, self.btn_restart, self.btn_open):
            bar.addWidget(widget)
        bar.addWidget(self.chk_autostart)
        bar.addStretch(1)
        bar.addWidget(self.btn_clear)
        right_layout.addLayout(bar)

        self.hint = QLabel()
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        right_layout.addWidget(self.hint)

        self.stack = QStackedWidget()
        right_layout.addWidget(self.stack, 1)

        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)
        self.statusBar().showMessage("Ready")

    # ------------------------------------------------------- add/edit/remove
    def _service_context_menu(self, point) -> None:
        item = self.list.itemAt(point)
        if item is None:
            return
        self.list.setCurrentRow(self.list.row(item))
        menu = QMenu(self)
        for label, slot in (
            ("Edit…", self.edit_service),
            ("Duplicate", self.duplicate_service),
            ("Remove…", self.remove_service),
        ):
            action = QAction(label, self)
            action.triggered.connect(slot)
            menu.addAction(action)
        menu.exec(self.list.mapToGlobal(point))

    def add_service(self) -> None:
        dialog = ServiceDialog(self, taken_ids={s.id for s in self.config.services})
        if dialog.exec() != QDialog.Accepted:
            return
        service = dialog.service()
        self.config.services.append(service)
        self.config.save()
        self._add_service(service)
        self._rebuild_tray_menu()
        self.list.setCurrentRow(len(self.config.services) - 1)
        self.statusBar().showMessage(f"Added {service.name}", 5000)

    def edit_service(self) -> None:
        service = self._current_service()
        if service is None:
            return
        runner = self.runners[service.id]
        if runner.is_active():
            QMessageBox.information(
                self, "Stop it first",
                f"{service.name} is {STATE_LABEL.get(runner.state, '').lower()}. "
                "Stop it before editing, so the change applies to the next start.",
            )
            return
        dialog = ServiceDialog(self, service=service,
                               taken_ids={s.id for s in self.config.services})
        if dialog.exec() != QDialog.Accepted:
            return
        index = self.config.services.index(service)
        updated = dialog.service()
        self.config.services[index] = updated
        self.config.save()

        # Rebuild this row's runner so the new argv/env take effect.
        self.runners[updated.id].deleteLater()
        runner = ServiceRunner(updated, self)
        runner.output.connect(lambda text, sid=updated.id: self.renderers[sid].feed(text))
        runner.state_changed.connect(lambda state, sid=updated.id: self._on_state(sid, state))
        runner.countdown.connect(lambda secs, sid=updated.id: self._on_countdown(sid, secs))
        self.runners[updated.id] = runner
        self.rows[updated.id].name.setText(updated.name)
        self.rows[updated.id].update_state(rn.STOPPED)
        self._on_row_changed(index)
        self._rebuild_tray_menu()
        self.statusBar().showMessage(f"Updated {updated.name}", 5000)

    def duplicate_service(self) -> None:
        service = self._current_service()
        if service is None:
            return
        import copy

        clone = copy.deepcopy(service)
        clone.name = f"{service.name} (copy)"
        clone.id = make_id(clone.name, {s.id for s in self.config.services})
        clone.autostart = False
        clone.port = None  # two services cannot hold the same port
        self.config.services.append(clone)
        self.config.save()
        self._add_service(clone)
        self._rebuild_tray_menu()
        self.list.setCurrentRow(len(self.config.services) - 1)

    def remove_service(self) -> None:
        service = self._current_service()
        if service is None:
            return
        runner = self.runners[service.id]
        running = runner.is_active() and runner.state != rn.ADOPTED
        answer = QMessageBox.question(
            self, "Remove service",
            f"Remove '{service.name}' from MicroTerminal?"
            + ("\n\nIt is running and will be stopped first." if running else "")
            + "\n\nThis only removes it from this list — no files on disk are deleted.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        if running:
            runner.shutdown()

        index = self.config.services.index(service)
        self.config.services.pop(index)
        self.config.save()

        self.list.takeItem(index)
        widget = self.stack.widget(index)
        self.stack.removeWidget(widget)
        widget.deleteLater()
        self.runners.pop(service.id).deleteLater()
        self.rows.pop(service.id, None)
        self.renderers.pop(service.id, None)

        self._rebuild_tray_menu()
        if self.config.services:
            self.list.setCurrentRow(min(index, len(self.config.services) - 1))
        self.statusBar().showMessage(f"Removed {service.name}", 5000)

    def _build_menu(self) -> None:
        menu = self.menuBar().addMenu("&Manager")

        for label, slot in (
            ("Add service…", self.add_service),
            ("Edit selected service…", self.edit_service),
            ("Remove selected service…", self.remove_service),
        ):
            action = QAction(label, self)
            action.triggered.connect(slot)
            menu.addAction(action)
        menu.addSeparator()

        self.act_app_autostart = QAction("Launch MicroTerminal at login", self, checkable=True)
        self.act_app_autostart.setChecked(autostart.is_enabled())
        self.act_app_autostart.toggled.connect(self._toggle_app_autostart)
        menu.addAction(self.act_app_autostart)

        menu.addSeparator()
        for label, target in (
            ("Open config folder", DATA_DIR),
            ("Open logs folder", LOG_DIR),
        ):
            action = QAction(label, self)
            action.triggered.connect(lambda _=False, p=target: self._reveal(p))
            menu.addAction(action)
        edit = QAction("Edit services.json", self)
        edit.triggered.connect(lambda: self._reveal(CONFIG_PATH))
        menu.addAction(edit)

        menu.addSeparator()
        quit_action = QAction("Quit (stops all services)", self)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(quit_action)

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip("MicroTerminal Manager")
        self.tray_menu = QMenu()
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _rebuild_tray_menu(self) -> None:
        self.tray_menu.clear()
        show = QAction("Show window", self)
        show.triggered.connect(self._show_window)
        self.tray_menu.addAction(show)
        self.tray_menu.addSeparator()

        for service in self.config.services:
            runner = self.runners.get(service.id)
            if runner is None:  # still being populated
                continue
            sub = self.tray_menu.addMenu(f"{STATE_LABEL.get(runner.state, '')}  ·  {service.name}")
            start = QAction("Start", self)
            start.setEnabled(not runner.is_active())
            start.triggered.connect(lambda _=False, r=runner: r.start())
            if runner.pending:
                stop = QAction(f"Cancel {runner.pending}", self)
                stop.triggered.connect(lambda _=False, r=runner: r.cancel_pending())
            else:
                stop = QAction("Stop", self)
                stop.setEnabled(runner.is_active())
                stop.triggered.connect(lambda _=False, r=runner: r.request_stop())
            restart = QAction("Restart", self)
            restart.setEnabled(runner.state != rn.ADOPTED and not runner.pending)
            restart.triggered.connect(lambda _=False, r=runner: r.request_restart())
            sub.addActions([start, stop, restart])

        self.tray_menu.addSeparator()
        quit_action = QAction("Quit MicroTerminal", self)
        quit_action.triggered.connect(self.quit_app)
        self.tray_menu.addAction(quit_action)

    # ---------------------------------------------------------------- services
    def _add_service(self, service) -> None:
        row = ServiceRow(service)
        item = QListWidgetItem()
        item.setSizeHint(QSize(0, 62))  # card height plus the 4px gaps above/below
        self.list.addItem(item)
        self.list.setItemWidget(item, row)
        self.rows[service.id] = row

        view = QTextEdit()
        view.setReadOnly(True)
        view.setWordWrapMode(QTextOption.NoWrap)
        view.document().setMaximumBlockCount(5000)  # whisper is chatty; MTM runs for days
        mono = QFont()
        mono.setFamilies(["Cascadia Mono", "Consolas", "Courier New"])
        mono.setPointSize(9)
        mono.setStyleHint(QFont.Monospace)
        view.setFont(mono)
        view.setStyleSheet(
            "QTextEdit { background:#12141a; color:#c8ccd4; border:1px solid #23262d;"
            " border-radius:6px; padding:6px; }"
        )
        self.stack.addWidget(view)
        self.renderers[service.id] = AnsiRenderer(view)

        runner = ServiceRunner(service, self)
        runner.output.connect(lambda text, sid=service.id: self.renderers[sid].feed(text))
        runner.state_changed.connect(lambda state, sid=service.id: self._on_state(sid, state))
        runner.countdown.connect(lambda secs, sid=service.id: self._on_countdown(sid, secs))
        self.runners[service.id] = runner

    def _start_autostart_services(self) -> None:
        for service in self.config.services:
            if service.autostart:
                self.runners[service.id].start()

    def _current_service(self):
        index = self.list.currentRow()
        return self.config.services[index] if 0 <= index < len(self.config.services) else None

    def _current_runner(self) -> ServiceRunner:
        return self.runners[self._current_service().id]

    # ------------------------------------------------------------------ events
    def _on_row_changed(self, index: int) -> None:
        if not 0 <= index < len(self.config.services):
            return
        service = self.config.services[index]
        self.stack.setCurrentIndex(index)
        for position, entry in enumerate(self.config.services):
            row = self.rows.get(entry.id)
            if row is not None:
                row.set_selected(position == index)
        self.chk_autostart.blockSignals(True)
        self.chk_autostart.setChecked(service.autostart)
        self.chk_autostart.blockSignals(False)
        self.btn_open.setEnabled(bool(service.url))
        self.hint.setText(service.note or "")
        self._sync_buttons()

    def _row_detail(self, runner: ServiceRunner) -> str:
        if runner.pending:
            return f"{runner.pending} in {runner.seconds_left}s"
        detail = runner.uptime()
        if runner.state in (rn.RUNNING, rn.ADOPTED) and runner.pid:
            detail = f"PID {runner.pid}" + (f" · {detail}" if detail else "")
        return detail

    def _on_state(self, service_id: str, state: str) -> None:
        runner = self.runners[service_id]
        self.rows[service_id].update_state(state, self._row_detail(runner))
        self._rebuild_tray_menu()
        if self._current_service() and service_id == self._current_service().id:
            self._sync_buttons()
        running = sum(1 for r in self.runners.values() if r.state in (rn.RUNNING, rn.ADOPTED))
        self.statusBar().showMessage(f"{running} of {len(self.runners)} services running")
        self.tray.setToolTip(f"MicroTerminal Manager — {running}/{len(self.runners)} running")

    def _refresh_rows(self) -> None:
        for service_id, runner in self.runners.items():
            if runner.state in (rn.RUNNING, rn.ADOPTED):
                self.rows[service_id].update_state(runner.state, self._row_detail(runner))

    def _on_countdown(self, service_id: str, seconds: int) -> None:
        runner = self.runners[service_id]
        self.rows[service_id].update_state(runner.state, self._row_detail(runner))
        if seconds in (0, runner.service.stop_countdown_s):  # began or ended
            self._rebuild_tray_menu()
        if self._current_service() and service_id == self._current_service().id:
            self._sync_buttons()

    def _stop_clicked(self) -> None:
        runner = self._current_runner()
        runner.cancel_pending() if runner.pending else runner.request_stop()

    def _sync_buttons(self) -> None:
        runner = self._current_runner()
        active = runner.is_active()
        self.btn_start.setEnabled(not active)
        if runner.pending:
            self.btn_stop.setText(f"Cancel {runner.pending} ({runner.seconds_left}s)")
            self.btn_stop.setEnabled(True)
            self.btn_restart.setEnabled(False)
            return
        self.btn_stop.setText("Stop")
        self.btn_stop.setEnabled(active and runner.state != rn.ADOPTED)
        self.btn_restart.setEnabled(runner.state != rn.ADOPTED)

    def _toggle_service_autostart(self, checked: bool) -> None:
        service = self._current_service()
        if service:
            service.autostart = checked
            self.config.save()

    def _open_url(self) -> None:
        service = self._current_service()
        if service and service.url:
            webbrowser.open(service.url)

    def _clear_log(self) -> None:
        self.stack.currentWidget().clear()

    def _reveal(self, path: Path) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))
        except Exception as exc:
            QMessageBox.warning(self, "MicroTerminal", f"Could not open {path}:\n{exc}")

    # --------------------------------------------------------------- autostart
    def _toggle_app_autostart(self, checked: bool) -> None:
        ok, message = autostart.enable() if checked else autostart.disable()
        self.statusBar().showMessage(message, 6000)
        if not ok:
            QMessageBox.warning(self, "MicroTerminal", message)
            self.act_app_autostart.blockSignals(True)
            self.act_app_autostart.setChecked(autostart.is_enabled())
            self.act_app_autostart.blockSignals(False)

    # ------------------------------------------------------------ window/tray
    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_window() if not self.isVisible() else self.hide()

    def _show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event) -> None:
        """Closing hides to the tray; services keep running. Quit really quits."""
        if self._really_quit:
            event.accept()
            return
        event.ignore()
        self.hide()
        self.tray.showMessage(
            "Still running",
            "MicroTerminal is in the tray. Your services are untouched.",
            app_icon(), 3000,
        )

    def quit_app(self) -> None:
        active = [r for r in self.runners.values() if r.state in (rn.RUNNING, rn.STARTING)]
        if active and self.config.confirm_quit:
            names = "\n".join(f"  • {r.service.name}" for r in active)
            answer = QMessageBox.question(
                self, "Quit MicroTerminal",
                f"These services will be stopped:\n\n{names}\n\nQuit anyway?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
        self.statusBar().showMessage("Stopping services...")
        QApplication.processEvents()
        for runner in self.runners.values():
            runner.shutdown()
        self._really_quit = True
        self.tray.hide()
        QApplication.quit()
