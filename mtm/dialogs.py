"""Add/edit dialog for a service."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
    QVBoxLayout, QWidget,
)

from .config import Service, argv_for_file, make_id, split_command

DIALOG_STYLE = """
    QDialog { background:#1e2127; }
    QLabel { color:#c8ccd4; font-size:12px; }
    QLabel#warn { color:#e5c07b; font-size:11px; }
    QLineEdit, QPlainTextEdit, QSpinBox {
        background:#12141a; color:#d6dae2; border:1px solid #3a4048;
        border-radius:4px; padding:5px; font-size:12px;
    }
    QPushButton {
        background:#2c313a; color:#d6dae2; border:1px solid #3a4048;
        border-radius:4px; padding:5px 12px; font-size:12px;
    }
    QPushButton:hover { background:#353b45; }
    QCheckBox { color:#c8ccd4; font-size:12px; }
"""


class ServiceDialog(QDialog):
    """Collects everything needed to build one Service."""

    def __init__(self, parent=None, service: Service | None = None, taken_ids: set[str] | None = None):
        super().__init__(parent)
        self.existing = service
        self.taken_ids = (taken_ids or set()) - ({service.id} if service else set())
        self.setWindowTitle("Edit service" if service else "Add service")
        self.setStyleSheet(DIALOG_STYLE)
        self.setMinimumWidth(640)

        form = QFormLayout()
        form.setSpacing(9)

        self.name = QLineEdit(service.name if service else "")
        self.name.setPlaceholderText("Futures Feed")

        self.command = QLineEdit(" ".join(_quote(a) for a in service.argv) if service else "")
        self.command.setPlaceholderText(r'cmd.exe /c "C:\path\to\futures.bat"')
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_command)
        command_row = _row(self.command, browse)

        self.cwd = QLineEdit(service.cwd if service else "")
        self.cwd.setPlaceholderText(r"C:\path\to")
        browse_cwd = QPushButton("Browse…")
        browse_cwd.clicked.connect(self._browse_cwd)
        cwd_row = _row(self.cwd, browse_cwd)

        self.port = QLineEdit(str(service.port) if service and service.port else "")
        self.port.setPlaceholderText("optional — enables adoption and status by port")

        self.url = QLineEdit(service.url or "" if service else "")
        self.url.setPlaceholderText("optional — adds an 'Open in browser' button")

        self.autostart = QCheckBox("Start this service when MicroTerminal starts")
        self.autostart.setChecked(service.autostart if service else False)

        self.env = QPlainTextEdit(
            "\n".join(f"{k}={v}" for k, v in service.env.items()) if service else ""
        )
        self.env.setPlaceholderText("KEY=value, one per line (merged over the normal environment)")
        self.env.setFixedHeight(64)

        self.grace = QSpinBox()
        self.grace.setRange(1, 120)
        self.grace.setSuffix(" s")
        self.grace.setValue(int((service.stop_grace_ms if service else 6000) / 1000))

        self.countdown = QSpinBox()
        self.countdown.setRange(0, 300)
        self.countdown.setSuffix(" s")
        self.countdown.setSpecialValueText("off")
        self.countdown.setToolTip(
            "Wait this long, with a Cancel button, before Stop or Restart does anything.\n"
            "Quitting MicroTerminal or removing the service does not wait."
        )
        self.countdown.setValue(service.stop_countdown_s if service else 0)

        self.note = QLineEdit(service.note if service else "")
        self.note.setPlaceholderText("optional reminder shown above the log")

        form.addRow("Name", self.name)
        form.addRow("Command", command_row)
        form.addRow("Working folder", cwd_row)
        form.addRow("Port", self.port)
        form.addRow("URL", self.url)
        form.addRow("Environment", self.env)
        form.addRow("Stop grace", self.grace)
        form.addRow("Stop countdown", self.countdown)
        form.addRow("Note", self.note)
        form.addRow("", self.autostart)

        self.warning = QLabel()
        self.warning.setObjectName("warn")
        self.warning.setWordWrap(True)
        self.command.textChanged.connect(self._update_warning)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.warning)
        layout.addWidget(buttons)
        self._update_warning()

    # ------------------------------------------------------------------ browse
    def _browse_command(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose the program or script to run", self.cwd.text() or str(Path.home()),
            "Runnable (*.exe *.bat *.cmd *.py *.sh *.ps1 *.vbs);;All files (*.*)",
        )
        if not path:
            return
        argv = argv_for_file(path)
        self.command.setText(" ".join(_quote(a) for a in argv))
        if not self.cwd.text():
            self.cwd.setText(str(Path(path).resolve().parent))
        if not self.name.text():
            self.name.setText(Path(path).stem.replace("_", " ").replace("-", " ").title())

    def _browse_cwd(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Choose the working folder", self.cwd.text() or str(Path.home())
        )
        if path:
            self.cwd.setText(str(Path(path)))

    # ---------------------------------------------------------------- validate
    def _update_warning(self) -> None:
        argv = split_command(self.command.text())
        if not argv:
            self.warning.setText("")
            return
        first = argv[0]
        messages = []
        if Path(first).suffix.lower() in (".bat", ".cmd"):
            messages.append(
                "A .bat cannot be launched directly — use  cmd.exe /c \"C:\\full\\path.bat\".  "
                "Pick it with Browse and this is filled in for you."
            )
        elif first.lower().endswith("cmd.exe") and len(argv) > 2:
            target = argv[2]
            if not Path(target).is_absolute():
                messages.append(
                    f"'{target}' is a relative path. cmd.exe may not find it depending on "
                    "environment; use the full path."
                )
        self.warning.setText("  ".join(messages))

    def _accept(self) -> None:
        name = self.name.text().strip()
        argv = split_command(self.command.text())
        cwd = self.cwd.text().strip()

        problems = []
        if not name:
            problems.append("Give the service a name.")
        if not argv:
            problems.append("Enter a command to run.")
        elif Path(argv[0]).suffix.lower() in (".bat", ".cmd"):
            problems.append("Wrap the .bat in  cmd.exe /c \"…\"  — it cannot be run directly.")
        elif Path(argv[0]).is_absolute() and not Path(argv[0]).exists():
            problems.append(f"'{argv[0]}' does not exist.")
        if not cwd:
            problems.append("Choose a working folder.")
        elif not Path(cwd).is_dir():
            problems.append(f"Working folder '{cwd}' does not exist.")
        if self.port.text().strip():
            try:
                value = int(self.port.text().strip())
                if not 1 <= value <= 65535:
                    raise ValueError
            except ValueError:
                problems.append("Port must be a number between 1 and 65535.")

        if problems:
            QMessageBox.warning(self, "Check these first", "\n\n".join(f"• {p}" for p in problems))
            return
        self.accept()

    # ------------------------------------------------------------------ result
    def service(self) -> Service:
        env: dict[str, str] = {}
        for line in self.env.toPlainText().splitlines():
            if "=" in line:
                key, _, value = line.partition("=")
                if key.strip():
                    env[key.strip()] = value.strip()
        port_text = self.port.text().strip()
        return Service(
            id=self.existing.id if self.existing else make_id(self.name.text(), self.taken_ids),
            name=self.name.text().strip(),
            argv=split_command(self.command.text()),
            cwd=self.cwd.text().strip(),
            autostart=self.autostart.isChecked(),
            env=env,
            port=int(port_text) if port_text else None,
            url=self.url.text().strip() or None,
            stop_grace_ms=self.grace.value() * 1000,
            stop_countdown_s=self.countdown.value(),
            note=self.note.text().strip(),
        )


def _row(*widgets) -> QWidget:
    container = QWidget()
    layout = QHBoxLayout(container)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    for widget in widgets:
        layout.addWidget(widget)
    return container


def _quote(argument: str) -> str:
    return f'"{argument}"' if " " in argument else argument
