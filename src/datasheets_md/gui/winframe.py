"""Windows: our own title bar (logo, menus, window buttons) in the native frame's place, as GitHub Desktop does.

The real frame stays: WM_NCCALCSIZE gives its whole area to Qt, and WM_NCHITTEST tells Windows which pixels
are the caption, a resize border or the maximise button. So Windows itself still drags the window,
maximises it on a double-click, snaps it (and shows the Windows 11 snap layouts over our maximise button),
resizes it, draws its shadow and rounds its corners. Nothing here runs outside Windows; `hit` has no
Windows calls, so it is tested everywhere.
"""
import ctypes
from ctypes import wintypes

WM_NCCALCSIZE, WM_NCHITTEST = 0x0083, 0x0084
WM_NCMOUSEMOVE, WM_NCLBUTTONDOWN, WM_NCLBUTTONUP, WM_NCMOUSELEAVE = 0x00A0, 0x00A1, 0x00A2, 0x02A2
HTCLIENT, HTCAPTION, HTMAXBUTTON = 1, 2, 9
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT, HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 10, 11, 12, 13, 14, 15, 16, 17
GWL_STYLE = -16
WS_CAPTION, WS_THICKFRAME, WS_SYSMENU = 0x00C00000, 0x00040000, 0x00080000
WS_MINIMIZEBOX, WS_MAXIMIZEBOX = 0x00020000, 0x00010000
SWP_FRAMECHANGED = 0x0001 | 0x0002 | 0x0004 | 0x0020      # NOSIZE | NOMOVE | NOZORDER | FRAMECHANGED
SM_CXSIZEFRAME, SM_CXPADDEDBORDER = 32, 92
DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND = 20, 33, 2
BORDER = 6                          # logical px along each edge that resize the window


class MARGINS(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int), ("top", ctypes.c_int), ("bottom", ctypes.c_int)]


class NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]


def hit(x, y, width, height, maximised, zone):
    """The WM_NCHITTEST answer for a point in the window (logical px). `zone`: what our title bar has
    there -- "max" (the maximise button), "control" (a menu or another button), "caption" (empty title
    bar) or None (below the title bar)."""
    if not maximised:
        left, right, top, bottom = x < BORDER, x >= width - BORDER, y < BORDER, y >= height - BORDER
        if top and left:
            return HTTOPLEFT
        if top and right:
            return HTTOPRIGHT
        if bottom and left:
            return HTBOTTOMLEFT
        if bottom and right:
            return HTBOTTOMRIGHT
        if left:
            return HTLEFT
        if right:
            return HTRIGHT
        if bottom:
            return HTBOTTOM
        if top and zone != "max":
            return HTTOP
    return {"max": HTMAXBUTTON, "caption": HTCAPTION}.get(zone, HTCLIENT)


def install(hwnd):
    """Give a frameless Qt window its native frame back (styles), the shadow, rounded corners and dark mode."""
    user32, dwmapi = ctypes.windll.user32, ctypes.windll.dwmapi
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    style = user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
    user32.SetWindowLongPtrW(hwnd, GWL_STYLE,
                             style | WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
    dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(MARGINS(0, 0, 1, 0)))     # the shadow
    for attribute, value in ((DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND), (DWMWA_USE_IMMERSIVE_DARK_MODE, 1)):
        value = ctypes.c_int(value)
        dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))
    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FRAMECHANGED)


def _frame_thickness(hwnd):
    """The part of a maximised window Windows pushes off-screen, in physical px."""
    user32 = ctypes.windll.user32
    dpi = user32.GetDpiForWindow(hwnd)
    return user32.GetSystemMetricsForDpi(SM_CXSIZEFRAME, dpi) + user32.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi)


def handle(window, message):
    """Window.nativeEvent on Windows: (handled, result). `window` answers zone(), toggle_maximised() and
    hover_max(bool)."""
    msg = wintypes.MSG.from_address(int(message))
    if msg.message == WM_NCCALCSIZE:
        if not msg.wParam:
            return False, 0
        if window.isMaximized():        # keep a maximised window's edges on the screen
            rect = NCCALCSIZE_PARAMS.from_address(msg.lParam).rgrc[0]
            inset = _frame_thickness(msg.hWnd)
            rect.left, rect.top, rect.right, rect.bottom = (rect.left + inset, rect.top + inset,
                                                            rect.right - inset, rect.bottom - inset)
        return True, 0                  # no non-client area: Qt draws all of it
    if msg.message == WM_NCHITTEST:
        x, y, zone = window.zone()
        return True, hit(x, y, window.width(), window.height(), window.isMaximized(), zone)
    if msg.message in (WM_NCLBUTTONDOWN, WM_NCLBUTTONUP) and msg.wParam == HTMAXBUTTON:
        if msg.message == WM_NCLBUTTONUP:
            window.toggle_maximised()
        return True, 0                  # ours to act on, not the default frame's
    if msg.message == WM_NCMOUSEMOVE:
        window.hover_max(msg.wParam == HTMAXBUTTON)
    elif msg.message == WM_NCMOUSELEAVE:
        window.hover_max(False)
    return False, 0
