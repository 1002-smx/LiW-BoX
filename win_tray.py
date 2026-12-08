"""
win_tray.py — Win32 原生系统托盘图标（ctypes 实现，绕开 Qt 的 QSystemTrayIcon）

背景：PySide6 的 QSystemTrayIcon 在本机 Windows 11 上注册后不显示图标
（isVisible 返回 True 但托盘区/溢出区都看不到）。本模块直接用 Win32
Shell_NotifyIcon API 注册托盘图标，并借用一个隐藏 QWidget 的原生窗口
接收托盘回调消息（Qt 会把发给它的消息送进 nativeEvent），全部逻辑都
跑在 Qt 主线程，无额外线程。

用法：
    tray = WinTrayIcon(icon_file, tooltip, on_activate=..., on_menu=...)
    if not tray.is_ok():
        tray = None  # 注册失败，调用方自行降级
    tray.show_message("标题", "内容")
    tray.hide() / tray.show()
    tray.close()   # 程序退出前调用
"""
import ctypes
import os
import sys
from ctypes import wintypes
from datetime import datetime

from PySide6.QtCore import QTimer, QObject
from PySide6.QtWidgets import QWidget

# ---------- Win32 常量 ----------
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIM_SETVERSION = 0x00000004
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001
NOTIFYICON_VERSION_4 = 4
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32

wintypes.ULONG_PTR = ctypes.c_size_t


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),  # 与 uTimeout 共用
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", wintypes.BYTE * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _TrayWidget(QWidget):
    """隐藏的原生窗口：接收托盘回调消息并转成 Qt 信号式调用"""

    def __init__(self, tray):
        super().__init__()
        self._tray = tray
        self._left_down_seen = False
        self.setWindowTitle("LiW-BoX tray message window")

    def _fire_left(self):
        cb = self._tray._on_activate
        if cb:
            QTimer.singleShot(0, cb)

    def _fire_menu(self, x=-1, y=-1):
        cb = self._tray._on_menu
        if cb:
            QTimer.singleShot(0, lambda: cb(x, y))

    def nativeEvent(self, eventType, message):
        # Qt 窗口的消息经 DispatchMessage 送达（windows_dispatcher_MSG），
        # 其他线程消息走 GetMessage（windows_generic_MSG）——两种都要接
        if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self._tray._cb_msg:
                # NOTIFYICON_VERSION_4：事件在 lParam 低 16 位（高 16 位是图标 ID），
                # 鼠标坐标在 wParam（低 16 位 X、高 16 位 Y）；旧协议下 lParam 就是事件本身
                event = msg.lParam & 0xFFFF
                if event == WM_LBUTTONDOWN:
                    # 有的系统只发 DOWN；先触发，随后到来的 UP 会被吞掉，避免双击动作
                    self._left_down_seen = True
                    self._fire_left()
                elif event == WM_LBUTTONUP:
                    if not self._left_down_seen:
                        # 只发 UP 的系统在这里触发
                        self._fire_left()
                    self._left_down_seen = False
                elif event == WM_LBUTTONDBLCLK:
                    self._left_down_seen = False
                    self._fire_left()
                elif event == WM_RBUTTONUP:
                    self._fire_menu(-1, -1)
                elif event == WM_CONTEXTMENU:
                    # v4：右键以 WM_CONTEXTMENU 送达，坐标在 wParam
                    self._fire_menu(msg.wParam & 0xFFFF, (msg.wParam >> 16) & 0xFFFF)
                return True, 0
        return super().nativeEvent(eventType, message)


class WinTrayIcon(QObject):
    """Win32 原生托盘图标。构造后立即注册；用 is_ok() 检查是否成功。"""

    def __init__(self, icon_file, tooltip, on_activate=None, on_menu=None, parent=None):
        super().__init__(parent)
        self._cb_msg = 0x0400 + 0x77  # WM_USER + 自定义值
        self._on_activate = on_activate
        self._on_menu = on_menu
        self._tooltip = tooltip
        self._icon_file = icon_file
        self._visible = False

        self._widget = _TrayWidget(self)
        self._hwnd = int(self._widget.winId())

        self._nid = NOTIFYICONDATAW()
        self._nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self._nid.hWnd = self._hwnd
        self._nid.uID = 1
        self._nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self._nid.uCallbackMessage = self._cb_msg
        self._nid.hIcon = self._load_icon()
        self._nid.szTip = (tooltip or "")[:127]

        self._ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)))
        self._last_error = ctypes.windll.kernel32.GetLastError()
        if self._ok:
            self._visible = True
            self._nid.uVersion = NOTIFYICON_VERSION_4
            shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(self._nid))
        else:
            self._write_diag()  # 只在注册失败时写诊断日志

    def _write_diag(self):
        """把托盘注册的关键信息写入 tray_diag.log（诊断用，可随时删除）"""
        try:
            kernel32 = ctypes.windll.kernel32
            tray_wnd = user32.FindWindowW("Shell_TrayWnd", None)
            h_desktop = user32.GetThreadDesktop(kernel32.GetCurrentThread())
            dbuf = ctypes.create_unicode_buffer(256)
            dneed = wintypes.DWORD()
            dret = user32.GetUserObjectInformationW(
                h_desktop, 2, dbuf, 512, ctypes.byref(dneed))
            lines = [
                "---- %s ----" % datetime.now().isoformat(timespec="seconds"),
                "NIM_ADD ok: %s" % self._ok,
                "NIM_ADD error: %s" % self._last_error,
                "Shell_TrayWnd hwnd: %s" % (tray_wnd or 0),
                "desktop query ret: %s name: %r" % (dret, dbuf.value),
                "owner hwnd: %s" % self._hwnd,
                "hicon: %s" % (self._nid.hIcon or 0),
                "icon file: %s" % self._icon_file,
                "TEMP env: %r" % os.environ.get("TEMP"),
                "TMP env: %r" % os.environ.get("TMP"),
                "cbSize: %s" % self._nid.cbSize,
            ]
            log_path = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "tray_diag.log")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n\n")
        except Exception:
            pass

    def is_ok(self) -> bool:
        return self._ok

    def last_error(self) -> int:
        """最近一次 Shell_NotifyIcon 的 Windows 错误码（诊断用）"""
        return self._last_error

    def _load_icon(self):
        hicon = user32.LoadImageW(
            None, self._icon_file, IMAGE_ICON, 0, 0,
            LR_LOADFROMFILE | LR_DEFAULTSIZE,
        )
        if not hicon:
            hicon = user32.LoadIconW(None, IDI_APPLICATION)
        return hicon

    def show(self):
        if self._ok and not self._visible:
            if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)):
                self._visible = True
                self._nid.uVersion = NOTIFYICON_VERSION_4
                shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(self._nid))

    def hide(self):
        if self._ok and self._visible:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self._visible = False

    def show_message(self, title, text, timeout_ms=3000):
        """气泡提示（与 QSystemTrayIcon.showMessage 参数顺序一致）"""
        if not self._ok:
            return
        self._nid.szInfoTitle = (title or "")[:63]
        self._nid.szInfo = (text or "")[:255]
        self._nid.dwInfoFlags = NIIF_INFO
        self._nid.uFlags = NIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        self._nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP

    def close(self):
        if self._ok and self._visible:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self._visible = False
        self._ok = False
