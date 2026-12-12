"""Database export in a background thread, with its progress shown in the status bar."""

import threading

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QToolButton, QWidget

from py_sqlite_editor.database import ExportCancelled, export_database


def format_size(size):
    units = ('bytes', 'KB', 'MB', 'GB', 'TB')
    index = 0
    while size >= 1024 and index < len(units) - 1:
        size /= 1024
        index += 1
    return f'{size:,.0f} {units[index]}' if index == 0 else f'{size:,.1f} {units[index]}'


class ExportThread(QThread):
    """Runs export_database(); it reads through its own connection, so the window stays usable."""

    progress = Signal(int, bool)  # per mille copied (-1: not known yet), waiting for another program's lock

    def __init__(self, source, target, snapshot=None, parent=None):
        super().__init__(parent)
        self.source = source
        self.target = target
        self.snapshot = snapshot
        self.result = None  # ExportResult when the export succeeded
        self.error = None  # the exception when it failed, ExportCancelled when it was cancelled
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    @property
    def cancelled(self):
        return self._cancel.is_set()

    def run(self):
        try:
            self.result = export_database(self.source, self.target, self.snapshot, self._report)
        except Exception as error:  # reported by the window, in the main thread
            self.error = error

    def _report(self, copied, total, waiting):
        if self._cancel.is_set():
            raise ExportCancelled()
        self.progress.emit(copied * 1000 // total if total else -1, waiting)


class ExportStatus(QWidget):
    """Status bar widget: progress of the running export and a button to cancel it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.thread = None
        self.label = QLabel()
        self.bar = QProgressBar()
        self.bar.setMaximumWidth(160)
        self.cancel_button = QToolButton()
        self.cancel_button.setText('Cancel')
        self.cancel_button.setToolTip('Stop the export; the target file is left unchanged')
        self.cancel_button.clicked.connect(self.cancel)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        layout.addWidget(self.cancel_button)
        self.hide()

    def track(self, thread):
        self.thread = thread
        thread.progress.connect(self._show_progress)
        self.label.setText('Exporting…')
        self.label.setToolTip(thread.target)
        self.bar.setRange(0, 0)  # busy indicator until the first step is done
        self.cancel_button.setEnabled(True)
        self.show()

    def clear(self):
        self.thread = None
        self.hide()

    def cancel(self):
        if self.thread is not None:
            self.thread.cancel()
            self.cancel_button.setEnabled(False)
            self.label.setText('Cancelling…')

    def _show_progress(self, per_mille, waiting):
        if self.thread is None or self.thread.cancelled:
            return
        if per_mille < 0:
            self.bar.setRange(0, 0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(per_mille)
        self.label.setText('Export waiting for another program…' if waiting else 'Exporting…')
