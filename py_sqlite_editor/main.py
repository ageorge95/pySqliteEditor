# VERSION=2
# https://github.com/ageorge95/ag95_repo_base

import ctypes
import os
import sys

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from py_sqlite_editor.main_window import MainWindow

APP_NAME = 'pySqliteEditor'
APP_ID = 'AG95.PySqliteEditor'  # Windows taskbar identity; rename for a new project
ORGANIZATION = 'AG95'  # QSettings location
ICON_FILE = 'icon.ico'
VERSION_FILE = 'version.txt'


def get_running_path(relative_path):
    """Return a bundled file's path in both source and PyInstaller builds."""
    base_path = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, relative_path)


def set_windows_app_id():
    """Give the app its own Windows taskbar identity.

    When run as python.exe, Windows groups the window under Python's taskbar
    entry and uses Python's icon. An explicit AppUserModelID makes the taskbar
    use the window icon instead, matching the compiled executable.
    """
    if sys.platform != 'win32':
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except (AttributeError, OSError):
        pass


class _GUID(ctypes.Structure):
    _fields_ = [('Data1', ctypes.c_ulong),
                ('Data2', ctypes.c_ushort),
                ('Data3', ctypes.c_ushort),
                ('Data4', ctypes.c_ubyte * 8)]


def _guid(text):
    guid = _GUID()
    ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return guid


def add_taskbar_button(hwnd):
    """Explicitly ask Explorer to show a taskbar button for hwnd (ITaskbarList::AddTab).

    Explorer sometimes misses the taskbar button of a window at startup,
    especially on slower machines. Calling this when the button already
    exists is harmless.
    """
    if sys.platform != 'win32':
        return
    try:
        ole32 = ctypes.windll.ole32
        ole32.CoInitialize(None)
        clsid_taskbar_list = _guid('{56FDF344-FD6D-11d0-958A-006097C9A090}')
        iid_taskbar_list = _guid('{56FDF342-FD6D-11d0-958A-006097C9A090}')
        taskbar_list = ctypes.c_void_p()
        if ole32.CoCreateInstance(ctypes.byref(clsid_taskbar_list), None, 1,  # CLSCTX_INPROC_SERVER
                                  ctypes.byref(iid_taskbar_list), ctypes.byref(taskbar_list)) != 0:
            return
        vtable = ctypes.cast(taskbar_list, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtable[2])
        hr_init = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p)(vtable[3])
        add_tab = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vtable[4])
        try:
            if hr_init(taskbar_list) == 0:
                add_tab(taskbar_list, hwnd)
        finally:
            release(taskbar_list)
    except (AttributeError, OSError, ValueError):
        pass


def read_version():
    """Return the version from version.txt, or 'dev' if it is missing."""
    try:
        with open(get_running_path(VERSION_FILE), 'r', encoding='utf-8') as file:
            return file.read().strip()
    except OSError:
        return 'dev'


def main():
    set_windows_app_id()
    app = QApplication(sys.argv)
    app.setOrganizationName(ORGANIZATION)
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(QIcon(get_running_path(ICON_FILE)))

    # Optional argument: a database file to open, e.g. 'START.bat my.db' or "Open with".
    path = sys.argv[1] if len(sys.argv) > 1 else None
    window = MainWindow(APP_NAME, read_version(), path)
    window.show()
    # Re-assert the taskbar button a few times: on slow machines Explorer may not be ready at first show
    for delay_ms in (500, 2000, 5000):
        QTimer.singleShot(delay_ms, lambda: add_taskbar_button(int(window.winId())))
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
