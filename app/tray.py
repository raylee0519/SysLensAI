"""Icon next to the clock: SysLens AI keeps watching while its window is closed."""
import threading

import win32api
import win32con
import win32gui

CLASS = "SysLensAI_tray"
WM_ICON, WM_OPEN = win32con.WM_APP + 1, win32con.WM_APP + 2
OPEN, QUIT = 1, 2


def show_running():
    """Ask a SysLens AI that is already running to open its window. False if there is none."""
    try:
        hwnd = win32gui.FindWindow(CLASS, None)
        if not hwnd:
            return False
        win32gui.PostMessage(hwnd, WM_OPEN, 0, 0)
        return True
    except win32gui.error:
        return False


class Tray:
    def __init__(self, icon_file, on_action):
        """on_action("open" | "quit") is called from the icon's own thread."""
        self.icon_file, self.on_action = str(icon_file), on_action
        self.tip, self.hwnd, self.shown = "SysLens AI", None, False
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(5)

    def _run(self):
        try:
            restarted = win32gui.RegisterWindowMessage("TaskbarCreated")  # the taskbar came back after a crash
            wc = win32gui.WNDCLASS()
            wc.hInstance, wc.lpszClassName = win32api.GetModuleHandle(None), CLASS
            wc.lpfnWndProc = {restarted: self._add, WM_ICON: self._clicked, WM_OPEN: self._open}
            win32gui.RegisterClass(wc)
            self.hwnd = win32gui.CreateWindow(CLASS, CLASS, win32con.WS_POPUP, 0, 0, 0, 0, 0, 0, wc.hInstance, None)
            size = win32api.GetSystemMetrics(win32con.SM_CXSMICON)
            self.icon = win32gui.LoadImage(0, self.icon_file, win32con.IMAGE_ICON, size, size, win32con.LR_LOADFROMFILE)
            self._add()
        except Exception:  # without the icon, closing the window ends the program as usual
            self.shown = False
        finally:
            self.ready.set()
        if self.hwnd:
            win32gui.PumpMessages()

    def _data(self):
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        return self.hwnd, 0, flags, WM_ICON, self.icon, self.tip[:127]

    def _add(self, *_):
        win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, self._data())
        self.shown = True
        return 0

    def set_tip(self, tip):
        self.tip = tip
        if self.shown:
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, self._data())
            except win32gui.error:
                pass

    def remove(self):
        if self.shown:
            self.shown = False
            try:
                win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 0))
            except win32gui.error:
                pass

    def _open(self, *_):
        self.on_action("open")
        return 0

    def _clicked(self, hwnd, msg, wparam, lparam):
        if lparam == win32con.WM_LBUTTONUP:
            self.on_action("open")
        elif lparam == win32con.WM_RBUTTONUP:
            self._menu(hwnd)
        return 0

    def _menu(self, hwnd):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0, self.tip)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, OPEN, "Open")
        win32gui.AppendMenu(menu, win32con.MF_STRING, QUIT, "Quit")
        x, y = win32gui.GetCursorPos()
        win32gui.SetForegroundWindow(hwnd)  # otherwise the menu stays open after a click elsewhere
        pick = win32gui.TrackPopupMenu(menu, win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY | win32con.TPM_RIGHTBUTTON,
                                       x, y, 0, hwnd, None)
        win32gui.PostMessage(hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)
        action = {OPEN: "open", QUIT: "quit"}.get(pick)
        if action:
            self.on_action(action)
