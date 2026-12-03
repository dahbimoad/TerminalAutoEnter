"""
Terminal Auto-Enter  —  targeted, zero-interruption Enter sender for Claude Code.

Plain PowerShell / CMD windows are classic Windows consoles. This app injects an
Enter keypress DIRECTLY into each selected console's input buffer using
AttachConsole + WriteConsoleInput. That means:

  * It only touches the terminals YOU pick (2, 3, however many).
  * It NEVER steals focus. You can browse, type, watch videos while it runs.
  * Enter goes into the console input buffer regardless of which window is active.

Pick your Claude terminals from the list, set an interval, hit Start. Ctrl+Alt+S
works from anywhere: it feeds every terminal it finds (sub-terminals excluded)
and stops again, so you never have to come back to the window.
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
import winreg
from tkinter import font as tkfont
from tkinter import messagebox, ttk, filedialog


BACKGROUND_ARGUMENT = "--background"
# At sign-in the taskbar is often not ready to accept a notification-area icon
# yet, and the app is started before it. Waiting a little beats giving up: 12
# tries, 2.5s apart, covers a slow sign-in without ever hanging the app.
BACKGROUND_TRAY_ATTEMPTS = 12
BACKGROUND_TRAY_RETRY_MS = 2500
STARTUP_REGISTRY_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_VALUE_NAME = "TerminalAutoEnter"


def resource_path(*parts):
    """Locate a bundled resource whether running from source or a PyInstaller
    onefile build (which unpacks data into sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def startup_command():
    """Command Windows should run at sign-in for this copy of the app."""
    if getattr(sys, "frozen", False):
        parts = [os.path.abspath(sys.executable), BACKGROUND_ARGUMENT]
    else:
        interpreter = sys.executable
        if os.path.basename(interpreter).lower() == "python.exe":
            pythonw = os.path.join(os.path.dirname(interpreter), "pythonw.exe")
            if os.path.exists(pythonw):
                interpreter = pythonw
        parts = [interpreter, os.path.abspath(__file__), BACKGROUND_ARGUMENT]
    return subprocess.list2cmdline(parts)


def startup_is_enabled():
    """Return whether this app has a per-user Windows sign-in entry."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_REGISTRY_KEY) as key:
            registered_command, _kind = winreg.QueryValueEx(key, STARTUP_VALUE_NAME)
            return bool(registered_command)
    except OSError:
        return False


def set_startup_enabled(enabled):
    """Add or remove this app from the current user's Windows sign-in apps."""
    if enabled:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, STARTUP_REGISTRY_KEY, access=winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(
                key, STARTUP_VALUE_NAME, 0, winreg.REG_SZ, startup_command()
            )
        return

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            STARTUP_REGISTRY_KEY,
            access=winreg.KEY_SET_VALUE,
        ) as key:
            winreg.DeleteValue(key, STARTUP_VALUE_NAME)
    except FileNotFoundError:
        return


# ---------------------------------------------------------------------------
# Updates
#
# The app ships as a per-user Inno Setup install, so upgrading is just the next
# setup .exe run silently over the top: same AppId, same folder, no UAC prompt.
# GitHub Releases is the feed and the release asset is that installer, so there
# is no server to run. Everything here is deliberately UI-free and failure
# tolerant: a check that cannot reach GitHub must never disturb the app.
# ---------------------------------------------------------------------------
APP_VERSION = "1.9.0"  # keep in step with MyAppVersion in the Inno script
UPDATE_REPO = "dahbimoad/TerminalAutoEnter"
UPDATE_API_URL = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
RELEASES_PAGE_URL = f"https://github.com/{UPDATE_REPO}/releases/latest"
SETTINGS_REGISTRY_KEY = r"Software\TerminalAutoEnter"
SKIPPED_VERSION_VALUE = "SkipVersion"
LAST_CHECK_VALUE = "LastUpdateCheck"
AUTO_CHECK_VALUE = "AutoUpdateCheck"
SHOW_PET_VALUE = "ShowPet"
PAUSE_WHILE_TYPING_VALUE = "PauseWhileTyping"
TYPING_GRACE_VALUE = "TypingGraceSeconds"  # REG_SZ, so fractions survive
PET_SIZE_VALUE = "PetSize"
PET_IDLE_OPACITY_VALUE = "PetIdleOpacity"
PET_LOCKED_VALUE = "PetLocked"
PET_IMAGE_PATH_VALUE = "PetImagePath"
# Inno records a per-user install under "{AppId}_is1".
INNO_UNINSTALL_KEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
    r"\{B8E7B2A1-6C4D-4E9A-9F3B-2D1A7C5E8F04}_is1"
)
UPDATE_CHECK_EVERY = 24 * 3600   # seconds between automatic checks
UPDATE_CHECK_DELAY = 4000        # ms after launch, so startup stays snappy
UPDATE_TIMEOUT = 15
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200


class UpdateCancelled(Exception):
    """The user pressed Cancel while the installer was downloading."""


def parse_version(text):
    """"v1.6.0" -> (1, 6, 0). Anything unparsable becomes 0 rather than raising,
    so one odd tag on GitHub can never break the check."""
    cleaned = (text or "").strip().lstrip("vV").split("+")[0].split("-")[0]
    numbers = []
    for chunk in cleaned.split(".")[:4]:
        digits = "".join(c for c in chunk if c.isdigit())
        numbers.append(int(digits) if digits else 0)
    while len(numbers) < 3:
        numbers.append(0)
    return tuple(numbers)


def is_newer(candidate, current):
    """Whether candidate is a later version than current."""
    return parse_version(candidate) > parse_version(current)


def setting_read(name, default=None):
    """Read one of our own HKCU settings."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SETTINGS_REGISTRY_KEY) as key:
            value, _kind = winreg.QueryValueEx(key, name)
            return value
    except OSError:
        return default


def setting_write(name, value):
    """Store one of our own HKCU settings. Best effort: a locked-down profile
    that refuses the write just means the setting does not stick."""
    kind = winreg.REG_DWORD if isinstance(value, int) else winreg.REG_SZ
    try:
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, SETTINGS_REGISTRY_KEY,
            access=winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, name, 0, kind, value)
    except OSError:
        pass


def auto_check_enabled():
    """Off unless the user turned it on. Checking for updates is a thing the app
    does on the user's say-so, not something it decides to do behind their back,
    so the daily check is opt-in and installing is always a separate yes."""
    try:
        return int(setting_read(AUTO_CHECK_VALUE, 0) or 0) == 1
    except (TypeError, ValueError):
        return False


def auto_check_due(now=None):
    """True when the daily automatic check has come round again."""
    if not auto_check_enabled():
        return False
    try:
        last = int(setting_read(LAST_CHECK_VALUE, 0) or 0)
    except (TypeError, ValueError):
        last = 0
    now = time.time() if now is None else now
    # A clock that moved backwards must not park the check forever.
    return not (0 < last <= now < last + UPDATE_CHECK_EVERY)


def installed_by_setup():
    """Whether this copy came from the installer, and can therefore be upgraded
    in place by a silent setup run. A portable exe or a source checkout gets the
    download page instead, because there is nothing for setup to replace."""
    if not getattr(sys, "frozen", False):
        return False
    views = (
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
    )
    for root_key, view in views:
        try:
            with winreg.OpenKey(root_key, INNO_UNINSTALL_KEY,
                                access=winreg.KEY_READ | view):
                return True
        except OSError:
            continue
    # Registry entry missing (a repaired or copied profile): the uninstaller
    # sitting next to the exe is the same evidence.
    folder = os.path.dirname(os.path.abspath(sys.executable))
    try:
        return any(name.lower().startswith("unins") and name.lower().endswith(".exe")
                   for name in os.listdir(folder))
    except OSError:
        return False


def pick_installer_asset(assets):
    """The setup .exe attached to a release, ignoring notes and checksums."""
    for asset in assets:
        name = (asset.get("name") or "").lower()
        if name.startswith("terminalautoenter-setup") and name.endswith(".exe"):
            return asset
    for asset in assets:
        if (asset.get("name") or "").lower().endswith(".exe"):
            return asset
    return None


def release_info(payload):
    """Reduce a GitHub release payload to the few fields the updater uses."""
    tag = (payload.get("tag_name") or payload.get("name") or "").strip()
    asset = pick_installer_asset(payload.get("assets") or []) or {}
    return {
        "version": tag.lstrip("vV"),
        "notes": (payload.get("body") or "").strip(),
        "page_url": payload.get("html_url") or RELEASES_PAGE_URL,
        "asset_url": asset.get("browser_download_url"),
        "asset_name": asset.get("name"),
        "asset_size": asset.get("size") or 0,
    }


def _request(url):
    return urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"TerminalAutoEnter/{APP_VERSION}",
    })


def fetch_latest_release(timeout=UPDATE_TIMEOUT):
    """Newest published release from GitHub. Drafts and pre-releases are not
    returned by this endpoint, so only real releases ever reach a user."""
    with urllib.request.urlopen(_request(UPDATE_API_URL), timeout=timeout) as response:
        return release_info(json.load(response))


def download_installer(url, destination, on_progress=None, cancel=None,
                       timeout=UPDATE_TIMEOUT):
    """Stream the setup exe to destination, reporting (done, total) bytes."""
    with urllib.request.urlopen(_request(url), timeout=timeout) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        with open(destination, "wb") as out:
            while True:
                if cancel is not None and cancel.is_set():
                    raise UpdateCancelled()
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if on_progress is not None:
                    on_progress(done, total)
    if total and done != total:
        raise OSError(f"download stopped at {done} of {total} bytes")
    return destination


def installer_arguments(relaunch_hidden=False):
    """Silent-upgrade switches. /SILENT still shows setup's own progress window,
    which is the honest thing to show while the app is being replaced, and
    /RELAUNCH is read by the installer script to start the new build."""
    args = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS",
            "/RELAUNCH=1"]
    if relaunch_hidden:
        args.append("/BACKGROUND=1")
    return args


def run_installer(path, relaunch_hidden=False):
    """Hand over to setup, detached, so it outlives the process it replaces."""
    return subprocess.Popen(
        [path] + installer_arguments(relaunch_hidden),
        close_fds=True,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
    )


def describe_error(error):
    """Short, human reason a check or download failed."""
    if isinstance(error, urllib.error.HTTPError):
        return f"GitHub returned {error.code}"
    if isinstance(error, urllib.error.URLError):
        return f"no connection ({error.reason})"
    return str(error) or error.__class__.__name__


# ---------------------------------------------------------------------------
# Win32 plumbing
# ---------------------------------------------------------------------------
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)


def enable_dpi_awareness():
    """
    Draw at the display's real pixel density.

    A DPI-unaware process renders at 96 DPI and lets Windows stretch the result,
    which on a scaled display (125%, 150%) smears every glyph and every rounded
    corner. SYSTEM_DPI_AWARE is chosen on purpose over per-monitor: it is the only
    mode where Tk actually reports the display DPI, and Tk then scales point-sized
    fonts to match, so text stays the right size and becomes sharp.

    Must run before the first window exists, hence the call at import time.
    """
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


enable_dpi_awareness()

# Device pixels per design pixel, filled in once a window exists (see App).
SCALE = 1.0


def px(n):
    """Design pixels -> device pixels at the current display scaling."""
    return int(round(n * SCALE))

KEY_EVENT = 0x0001
VK_RETURN = 0x0D

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
INVALID_HANDLE_VALUE = wt.HANDLE(-1).value

# Explicit prototypes — without these, ctypes assumes 32-bit ints and TRUNCATES
# 64-bit handles, which silently breaks everything on 64-bit Windows.
kernel32.FreeConsole.restype = wt.BOOL
kernel32.AttachConsole.argtypes = [wt.DWORD]
kernel32.AttachConsole.restype = wt.BOOL
kernel32.CreateFileW.argtypes = [
    wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p,
    wt.DWORD, wt.DWORD, wt.HANDLE,
]
kernel32.CreateFileW.restype = wt.HANDLE
kernel32.WriteConsoleInputW.argtypes = [
    wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
]
kernel32.WriteConsoleInputW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.GetConsoleTitleW.argtypes = [wt.LPWSTR, wt.DWORD]
kernel32.GetConsoleTitleW.restype = wt.DWORD
kernel32.GetConsoleWindow.argtypes = []
kernel32.GetConsoleWindow.restype = wt.HWND
kernel32.GetTickCount.argtypes = []
kernel32.GetTickCount.restype = wt.DWORD
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
user32.GetLastInputInfo.restype = wt.BOOL

# Global hotkey. RegisterHotKey with a NULL window posts WM_HOTKEY to the queue
# of the THREAD that registered it, so registering and pumping messages must
# happen on the same thread (see HotkeyListener).
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000  # one WM_HOTKEY per press, not one per key-repeat tick
HOTKEY_ID = 1
ERROR_HOTKEY_ALREADY_REGISTERED = 1409

user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.GetMessageW.argtypes = [
    ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT,
]
user32.GetMessageW.restype = ctypes.c_int
user32.PostThreadMessageW.argtypes = [
    wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM,
]
user32.PostThreadMessageW.restype = wt.BOOL
kernel32.GetCurrentThreadId.restype = wt.DWORD

# Notification-area icon. It owns a small hidden native window on a
# private thread, so the Tk window can be fully withdrawn from the taskbar.
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_TRAYICON = 0x8001
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
TRAY_OPEN_ID = 1001
TRAY_EXIT_ID = 1002

WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("hWnd", wt.HWND),
        ("uID", wt.UINT),
        ("uFlags", wt.UINT),
        ("uCallbackMessage", wt.UINT),
        ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128),
        ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD),
        ("szInfo", wt.WCHAR * 256),
        ("uTimeoutOrVersion", wt.UINT),
        ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wt.HICON),
    ]


shell32 = ctypes.WinDLL("shell32", use_last_error=True)
shell32.Shell_NotifyIconW.argtypes = [
    wt.DWORD, ctypes.POINTER(NOTIFYICONDATAW)
]
shell32.Shell_NotifyIconW.restype = wt.BOOL
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GetModuleHandleW.restype = wt.HMODULE
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wt.ATOM
user32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
user32.UnregisterClassW.restype = wt.BOOL
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.LoadImageW.argtypes = [
    wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT
]
user32.LoadImageW.restype = wt.HANDLE
user32.DestroyIcon.argtypes = [wt.HICON]
user32.DestroyIcon.restype = wt.BOOL
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.CreatePopupMenu.restype = wt.HMENU
user32.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
user32.AppendMenuW.restype = wt.BOOL
user32.DestroyMenu.argtypes = [wt.HMENU]
user32.DestroyMenu.restype = wt.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.GetCursorPos.restype = wt.BOOL
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.TrackPopupMenu.argtypes = [
    wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, ctypes.c_void_p,
]
user32.TrackPopupMenu.restype = wt.UINT

# Notification window. WS_EX_NOACTIVATE is what keeps the toast from stealing
# focus, which matters more here than anywhere else: not interrupting you is the
# whole point of this app. SPI_GETWORKAREA keeps it clear of the taskbar.
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SPI_GETWORKAREA = 0x0030
SM_XVIRTUALSCREEN = 76
GA_ROOT = 2
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND

user32.SystemParametersInfoW.argtypes = [
    wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT,
]
user32.SystemParametersInfoW.restype = wt.BOOL
# the Ptr variants are the correct ones on 64-bit; fall back for safety
_get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
_set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
_get_long.argtypes = [wt.HWND, ctypes.c_int]
_get_long.restype = ctypes.c_ssize_t
_set_long.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_ssize_t]
_set_long.restype = ctypes.c_ssize_t


def work_area():
    """Desktop rectangle excluding the taskbar, as (left, top, right, bottom)."""
    r = wt.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(r), 0):
        return r.left, r.top, r.right, r.bottom
    return 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)


def frame_hwnd(win):
    """
    The real top-level HWND behind a Tk window.

    winfo_id() returns the WS_CHILD window Tk draws into, not the frame Windows
    manages. Window styles and DWM attributes have to go on the frame: applied to
    the child they are silently ignored (DwmSetWindowAttribute answers
    E_HANDLE), which is why anything set from winfo_id() appears to do nothing.
    """
    return user32.GetAncestor(wt.HWND(win.winfo_id()), GA_ROOT)


def make_unfocusable(hwnd):
    """Stop a window from ever taking focus, or showing in the taskbar."""
    ex = _get_long(hwnd, GWL_EXSTYLE)
    _set_long(hwnd, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)


def dark_titlebar(win):
    """Paint a window's native title bar dark to match the app (Win10 20H1+)."""
    try:
        hwnd = frame_hwnd(win) or win.winfo_id()
        dwm = ctypes.WinDLL("dwmapi")
        value = ctypes.c_int(1)
        # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+/Win11); 19 = older.
        for attr in (20, 19):
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                         ctypes.sizeof(value)) == 0:
                return True
    except Exception:
        pass
    return False


def round_window(hwnd, w, h, radius):
    """
    Give a borderless window rounded corners.

    Ask DWM first: it rounds during composition, so the curve is anti-aliased and
    scales itself with the display, exactly like a native notification. A GDI
    region cannot do that, it clips whole pixels and leaves a visible staircase.
    The region is only the Windows 10 fallback, where DWM has no such attribute.
    """
    pref = ctypes.c_int(DWMWCP_ROUND)
    try:
        hr = dwmapi.DwmSetWindowAttribute(
            wt.HWND(hwnd), ctypes.c_uint(DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(pref), ctypes.sizeof(pref))
        if hr == 0:
            return
    except Exception:
        pass
    rgn = gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, radius * 2, radius * 2)
    if rgn:
        # the system takes ownership of the region, so do not delete it here
        user32.SetWindowRgn(hwnd, rgn, True)


def pick_font(*families):
    """First installed family from the list, so the newest Windows UI face is
    used when present without breaking on older machines."""
    available = {f.lower() for f in tkfont.families()}
    for fam in families:
        if fam.lower() in available:
            return fam
    return families[-1]


def mix(c1, c2, t):
    """Blend two #rrggbb colours, t running 0 -> 1."""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02x%02x%02x" % tuple(
        round(x + (y - x) * t) for x, y in zip(a, b)
    )


def aa_disc(diameter, colour, bg_at, samples=4):
    """
    A filled circle as a finished bitmap, anti-aliased here in Python.

    The Tk canvas draws no anti-aliasing whatsoever, so create_oval at badge size
    comes out as a visibly stepped blob. Coverage is measured on a sub-pixel grid
    instead and blended against the background, which the caller supplies per row
    via bg_at(y) because the card behind the dot is a gradient. Sizes here are a
    dozen pixels across, so the cost is nothing.
    """
    d = max(2, diameter)
    r = d / 2.0
    step = 1.0 / samples
    offsets = [(i + 0.5) * step for i in range(samples)]
    rows = []
    for y in range(d):
        bg = bg_at(y)
        row = []
        for x in range(d):
            hits = 0
            for dy in offsets:
                py = y + dy - r
                for dx in offsets:
                    px_ = x + dx - r
                    if px_ * px_ + py * py <= r * r:
                        hits += 1
            row.append(bg if not hits
                       else mix(bg, colour, hits / (samples * samples)))
        rows.append("{" + " ".join(row) + "}")
    img = tk.PhotoImage(width=d, height=d)
    img.put(" ".join(rows))
    return img

# Rounded corners on the notification card, and its Windows 10 fallback.
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
dwmapi.DwmSetWindowAttribute.argtypes = [
    wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD,
]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
gdi32.CreateRoundRectRgn.restype = wt.HRGN
user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
user32.SetWindowRgn.restype = ctypes.c_int

# For reading another process's current working directory out of its PEB.
ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
PROCESS_TERMINATE = 0x0001
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
kernel32.TerminateProcess.restype = wt.BOOL
kernel32.ReadProcessMemory.argtypes = [
    wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
    ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wt.BOOL


class PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Reserved1", ctypes.c_void_p),
        ("PebBaseAddress", ctypes.c_void_p),
        ("Reserved2", ctypes.c_void_p * 2),
        ("UniqueProcessId", ctypes.c_void_p),
        ("Reserved3", ctypes.c_void_p),
    ]


# AttachConsole/FreeConsole change process-wide state, so every console
# operation (sending Enter, reading a title) must be serialized.
_console_lock = threading.Lock()

TH32CS_SNAPPROCESS = 0x00000002
CONSOLE_CLASS = "ConsoleWindowClass"
WT_WINDOW_CLASS = "CASCADIA_HOSTING_WINDOW_CLASS"
TERMINAL_HOSTS = {"windowsterminal.exe", "openconsole.exe"}
SHELL_NAMES = {"powershell.exe", "pwsh.exe", "cmd.exe"}
# default titles that say nothing about what the terminal is doing
GENERIC_TITLES = ("windows powershell", "command prompt",
                  "c:\\windows\\system32\\cmd.exe")
# processes that are the console host, not something the user "runs"
IGNORE_CHILDREN = {"conhost.exe", "openconsole.exe"}


class _uChar(ctypes.Union):
    _fields_ = [("UnicodeChar", wt.WCHAR), ("AsciiChar", ctypes.c_char)]


class KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", wt.BOOL),
        ("wRepeatCount", wt.WORD),
        ("wVirtualKeyCode", wt.WORD),
        ("wVirtualScanCode", wt.WORD),
        ("uChar", _uChar),
        ("dwControlKeyState", wt.DWORD),
    ]


class _Event(ctypes.Union):
    # KEY_EVENT_RECORD is the largest member we use; this makes INPUT_RECORD
    # the correct 20-byte size the API expects.
    _fields_ = [("KeyEvent", KEY_EVENT_RECORD)]


class INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", wt.WORD), ("Event", _Event)]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


def snapshot_processes():
    """Return {pid: (exe_name_lower, parent_pid)}."""
    procs = {}
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == -1:
        return procs
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                procs[entry.th32ProcessID] = (
                    entry.szExeFile.lower(),
                    entry.th32ParentProcessID,
                )
                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return procs


EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def find_console_windows():
    """
    Return a list of dicts for every visible classic console window:
    {hwnd, title, client_pid, client_name}. client_pid is the shell process
    (powershell/cmd) that AttachConsole needs.
    """
    procs = snapshot_processes()
    results = []

    def resolve_client(pid):
        """Given the window's owning pid, find the shell process to attach to."""
        name, parent = procs.get(pid, ("", 0))
        if name in SHELL_NAMES:
            return pid, name
        if name == "conhost.exe":
            # conhost's parent is the shell that owns the console.
            pname, _ = procs.get(parent, ("", 0))
            if pname in SHELL_NAMES:
                return parent, pname
            return parent, pname or "unknown"
        return pid, name or "unknown"

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if cls.value != CONSOLE_CLASS:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        client_pid, client_name = resolve_client(pid.value)
        results.append(
            {
                "hwnd": hwnd,
                "title": buf.value or "(no title)",
                "client_pid": client_pid,
                "client_name": client_name,
            }
        )
        return True

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return results


def send_enter_to_pid(pid):
    """
    Inject a single Enter into the console owned by `pid`, without focus.
    Works for both classic consoles and Windows Terminal (ConPTY) tabs.
    Returns True on success.
    """
    with _console_lock:
        kernel32.FreeConsole()  # detach from whatever we might be attached to
        if not kernel32.AttachConsole(pid):
            return False
        ok = False
        h = INVALID_HANDLE_VALUE
        try:
            # Open the attached console's input buffer directly. GetStdHandle is
            # unreliable after the free/attach dance; CONIN$ always resolves to
            # the currently attached console.
            h = kernel32.CreateFileW(
                "CONIN$",
                GENERIC_READ | GENERIC_WRITE,
                FILE_SHARE_READ | FILE_SHARE_WRITE,
                None,
                OPEN_EXISTING,
                0,
                None,
            )
            if h and h != INVALID_HANDLE_VALUE:
                recs = (INPUT_RECORD * 2)()
                for i, down in enumerate((1, 0)):
                    recs[i].EventType = KEY_EVENT
                    ke = recs[i].Event.KeyEvent
                    ke.bKeyDown = down
                    ke.wRepeatCount = 1
                    ke.wVirtualKeyCode = VK_RETURN
                    ke.wVirtualScanCode = 0x1C
                    ke.uChar.UnicodeChar = "\r"
                    ke.dwControlKeyState = 0
                written = wt.DWORD(0)
                ok = bool(
                    kernel32.WriteConsoleInputW(
                        h, recs, 2, ctypes.byref(written)
                    )
                )
        finally:
            if h and h != INVALID_HANDLE_VALUE:
                kernel32.CloseHandle(h)
            kernel32.FreeConsole()
        return ok


# ---------------------------------------------------------------------------
# Typing guard
#
# An injected Enter lands in the console input queue whether or not the user
# is in the middle of typing there, so a short interval can submit a message
# half-written. The focused terminal is held while keyboard/mouse input is
# recent and released again a user-chosen number of seconds (the "grace")
# after the last keystroke. Windows Terminal tabs share one top-level window,
# so when that window has focus every WT tab waits; classic consoles match
# their exact window.
# ---------------------------------------------------------------------------
TYPING_GRACE_DEFAULT = 3.0
# Below half a second the hold ends between two keystrokes of normal typing;
# past a minute it reads as "the app stopped working".
TYPING_GRACE_MIN = 0.5
TYPING_GRACE_MAX = 60.0


def clamp_typing_grace(seconds):
    """Keep a grace value inside the range the guard is meaningful for."""
    return min(TYPING_GRACE_MAX, max(TYPING_GRACE_MIN, seconds))


def stored_typing_grace():
    """The saved grace in seconds, or the default when none is saved or the
    saved text is not a number."""
    try:
        saved = float(setting_read(TYPING_GRACE_VALUE, TYPING_GRACE_DEFAULT))
    except (TypeError, ValueError):
        return TYPING_GRACE_DEFAULT
    return clamp_typing_grace(saved)


def foreground_terminal():
    """
    (hwnd, kind) of the terminal window in front: "classic" for a classic
    console window, "wt" for a Windows Terminal window, (0, "") for anything
    else - including the app's own window - and for no window at all.
    """
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0, ""
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value == CONSOLE_CLASS:
        return hwnd, "classic"
    if cls.value == WT_WINDOW_CLASS:
        return hwnd, "wt"
    return 0, ""


def idle_milliseconds():
    """
    Time since the last keyboard or mouse input in this session. Unknown reads
    as 0 ("just typed"), because missing a too-early Enter costs a lost
    message while one delayed Enter costs only the grace period.
    """
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    return (kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF


def console_window_of(pid):
    """
    HWND a shell's console draws into, 0 when it cannot be reached. A classic
    console reports its visible window; a Windows Terminal tab reports a
    hidden pseudoconsole window that can never be the foreground window.
    """
    with _console_lock:
        kernel32.FreeConsole()
        if not kernel32.AttachConsole(pid):
            return 0
        try:
            return kernel32.GetConsoleWindow() or 0
        finally:
            kernel32.FreeConsole()


def get_process_cwd(pid):
    """Read a process's current working directory from its PEB (64-bit).
    Best-effort; returns '' on any failure (access denied, WOW64, etc.)."""
    h = kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return ""

    def read(addr, size):
        buf = (ctypes.c_char * size)()
        n = ctypes.c_size_t(0)
        if not kernel32.ReadProcessMemory(
            h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n)
        ):
            return None
        return buf.raw[: n.value]

    try:
        pbi = PROCESS_BASIC_INFORMATION()
        if ntdll.NtQueryInformationProcess(
            h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), None
        ) != 0 or not pbi.PebBaseAddress:
            return ""
        peb = pbi.PebBaseAddress
        d = read(peb + 0x20, 8)          # PEB.ProcessParameters
        if not d:
            return ""
        params = int.from_bytes(d, "little")
        us = read(params + 0x38, 16)     # RTL_..._PARAMETERS.CurrentDirectory (UNICODE_STRING)
        if not us:
            return ""
        length = int.from_bytes(us[0:2], "little")
        buf_ptr = int.from_bytes(us[8:16], "little")
        if not length or not buf_ptr:
            return ""
        raw = read(buf_ptr, length)
        if not raw:
            return ""
        return raw.decode("utf-16-le", "replace").rstrip("\\").strip()
    finally:
        kernel32.CloseHandle(h)


def kill_process_tree(pid):
    """
    Terminate `pid` and every process running under it (the shell plus whatever
    it launched). Descendants are killed first so a dying shell cannot leave
    orphans behind. Returns the number of processes actually terminated.
    """
    procs = snapshot_processes()
    children = {}
    for cpid, (_n, parent) in procs.items():
        children.setdefault(parent, []).append(cpid)

    order = []          # deepest-first kill order
    stack = [pid]
    seen = {pid}
    while stack:
        p = stack.pop()
        order.append(p)
        for c in children.get(p, []):
            if c not in seen:
                seen.add(c)
                stack.append(c)
    order.reverse()

    killed = 0
    for p in order:
        h = kernel32.OpenProcess(PROCESS_TERMINATE, False, p)
        if not h:
            continue
        try:
            if kernel32.TerminateProcess(h, 1):
                killed += 1
        finally:
            kernel32.CloseHandle(h)
    return killed


def _console_title(pid):
    """Read the console/tab title for a shell pid (best-effort, for labels)."""
    with _console_lock:
        kernel32.FreeConsole()
        if not kernel32.AttachConsole(pid):
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            kernel32.GetConsoleTitleW(buf, 512)
            return buf.value or ""
        finally:
            kernel32.FreeConsole()


def find_targets():
    """
    Unified list of feedable terminals:
      * Windows Terminal tabs  (shell under WindowsTerminal.exe)  -> kind 'wt'
      * Classic console windows                                   -> kind 'classic'
    Each item: {pid, label, kind, nested, root_pid}. `pid` is what
    send_enter_to_pid() needs. `nested` marks a sub-terminal (a shell spawned by
    a program running inside a tab, e.g. Claude Code's or Codex's own shells)
    rather than a terminal the user opened.
    """
    procs = snapshot_processes()
    children = {}
    for cpid, (_n, parent) in procs.items():
        children.setdefault(parent, []).append(cpid)

    def tab_ancestry(pid, maxdepth=12):
        """
        Walk up from a shell pid looking for a Windows Terminal host.

        Returns (found, hops, owner, root_pid):
          found    - a terminal host was reached
          hops     - real processes between the shell and the host, so 0 means
                     the shell IS the tab and anything higher means it was
                     spawned by something running inside that tab
          owner    - exe that spawned a nested shell ('claude.exe', 'node.exe')
          root_pid - pid of the top-level tab shell this descends from
        """
        p = pid
        owner = ""
        hops = 0
        for _ in range(maxdepth):
            name, parent = procs.get(p, ("", 0))
            if not parent or parent == p:
                return False, hops, owner, p
            pname = procs.get(parent, ("", 0))[0]
            if pname in TERMINAL_HOSTS:
                return True, hops, owner, p
            # conhost is the console host, not a process the user launched
            if pname != "conhost.exe":
                hops += 1
                if not owner:
                    owner = pname
            p = parent
        return False, hops, owner, p

    def deepest_child(pid):
        """pid of the deepest non-host descendant (the foreground program),
        or `pid` itself if the shell is idle at its prompt."""
        for cpid in children.get(pid, []):
            cname = procs.get(cpid, ("", 0))[0]
            if cname and cname not in IGNORE_CHILDREN:
                return deepest_child(cpid)
        return pid

    def short_cwd(path):
        """Keep the last two path components so long paths stay readable."""
        if not path:
            return ""
        parts = path.replace("/", "\\").split("\\")
        return "\\".join(parts[-2:]) if len(parts) > 2 else path

    targets = []
    seen = set()

    # --- Windows Terminal tabs (and the sub-shells running inside them) ---
    for pid, (name, _parent) in procs.items():
        if name not in SHELL_NAMES:
            continue
        found, hops, owner, root_pid = tab_ancestry(pid)
        if not found:
            continue
        nested = hops > 0
        title = _console_title(pid).strip()
        if title.lower() in GENERIC_TITLES:
            title = ""
        fg_pid = deepest_child(pid)
        fg_name = procs.get(fg_pid, ("", 0))[0]
        fg = fg_name[:-4] if fg_name.endswith(".exe") else fg_name
        cwd = short_cwd(get_process_cwd(fg_pid))
        shell = name[:-4]
        via = owner[:-4] if owner.endswith(".exe") else owner
        if nested:
            parts = [f"└ sub {shell}"]
            if via:
                parts.append(f"via {via}")
        else:
            parts = [f"WT {shell}"]
        if cwd:
            parts.append(cwd)
        if title:
            parts.append(f"'{title[:35]}'")
        if fg and fg_pid != pid:
            parts.append(f"[{fg}]")
        targets.append({
            "pid": pid, "label": "  ".join(parts), "kind": "wt",
            "nested": nested, "root_pid": root_pid, "shell": shell,
            "owner": via if nested else "", "cwd": cwd, "title": title,
            "prog": fg if fg_pid != pid else "",
        })
        seen.add(pid)

    # --- Classic console windows ---
    # A visible console window is always a real terminal, never a sub-shell:
    # sub-shells run on a pseudoconsole and have no window of their own.
    for c in find_console_windows():
        if c["client_pid"] in seen:
            continue
        fg_pid = deepest_child(c["client_pid"])
        cwd = short_cwd(get_process_cwd(fg_pid))
        fg_name = procs.get(fg_pid, ("", 0))[0]
        fg = fg_name[:-4] if fg_name.endswith(".exe") else fg_name
        shell = c["client_name"]
        shell = shell[:-4] if shell.endswith(".exe") else shell
        title = "" if c["title"].lower() in GENERIC_TITLES else c["title"]
        parts = ["Console"]
        if cwd:
            parts.append(cwd)
        parts.append(f"'{c['title'][:35]}'")
        targets.append({
            "pid": c["client_pid"], "label": "  ".join(parts), "kind": "classic",
            "nested": False, "root_pid": c["client_pid"], "shell": shell,
            "owner": "", "cwd": cwd, "title": title,
            "prog": fg if fg_pid != c["client_pid"] else "",
        })
        seen.add(c["client_pid"])

    # Real terminals first, then sub-shells grouped under the tab they belong to.
    targets.sort(key=lambda t: (
        t["nested"], t["kind"] != "wt", t["root_pid"], t["pid"]
    ))
    return targets


# ---------------------------------------------------------------------------
# Single instance
#
# Two copies fight over everything that is system-wide: only the first one gets
# Ctrl+Alt+S, both drop an icon in the notification area, and both feed the same
# terminals, so every Enter lands twice. The sign-in copy starts hidden by
# design, so launching a second one by accident is easy. A named mutex decides
# who runs, and a named event is the doorbell the newcomer rings before quitting
# so the copy already running comes to the front instead.
# ---------------------------------------------------------------------------
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000
INFINITE = 0xFFFFFFFF
# The name carries the AppId, so nothing else on the machine can collide with
# it. "Local\" scopes it to the sign-in session, which is what we want: a
# second user signed in at the same time gets their own copy.
INSTANCE_NAME = "Local\\TerminalAutoEnter-B8E7B2A1"

kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.CreateEventW.argtypes = [wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR]
kernel32.CreateEventW.restype = wt.HANDLE
kernel32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
kernel32.OpenEventW.restype = wt.HANDLE
kernel32.SetEvent.argtypes = [wt.HANDLE]
kernel32.SetEvent.restype = wt.BOOL
kernel32.WaitForMultipleObjects.argtypes = [
    wt.DWORD, ctypes.POINTER(wt.HANDLE), wt.BOOL, wt.DWORD,
]
kernel32.WaitForMultipleObjects.restype = wt.DWORD


class SingleInstance:
    """Decides whether this process is the one copy of the app that runs."""

    def __init__(self, name=INSTANCE_NAME):
        # The name is a parameter only so the tests can use one of their own
        # instead of fighting the copy the user has running.
        self._mutex_name = name + "-Instance"
        self._event_name = name + "-Show"
        self._mutex = None
        self._show_event = None
        self._quit_event = None
        self._thread = None

    def claim(self):
        """
        Become THE instance, or report that one is already running.

        The doorbell is created here rather than once the window is up, so a
        second launch during our own slow start still finds it. The event is
        auto-reset, so a ring that arrives before anyone is listening is not
        lost: the listener sees it the moment it starts waiting.
        """
        self._mutex = kernel32.CreateMutexW(None, False, self._mutex_name)
        if not self._mutex:
            return True  # cannot tell, so run rather than refuse to start
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(self._mutex)
            self._mutex = None
            return False
        self._show_event = kernel32.CreateEventW(
            None, False, False, self._event_name
        )
        return True

    def ring(self):
        """Ask the copy that is already running to show itself."""
        doorbell = kernel32.OpenEventW(
            EVENT_MODIFY_STATE, False, self._event_name
        )
        if not doorbell:
            return False
        rang = bool(kernel32.SetEvent(doorbell))
        kernel32.CloseHandle(doorbell)
        return rang

    def listen(self, root, on_ring):
        """Call `on_ring` on the Tk thread whenever a second launch rings."""
        if not self._show_event:
            return
        self._quit_event = kernel32.CreateEventW(None, True, False, None)
        if not self._quit_event:
            return
        self._thread = threading.Thread(
            target=self._wait, args=(root, on_ring), daemon=True
        )
        self._thread.start()

    def _wait(self, root, on_ring):
        doorbells = (wt.HANDLE * 2)(self._show_event, self._quit_event)
        while True:
            woken = kernel32.WaitForMultipleObjects(2, doorbells, False, INFINITE)
            if woken != WAIT_OBJECT_0:
                return  # release() asked us to stop, or the wait itself broke
            try:
                root.after(0, on_ring)
            except tk.TclError:
                return  # the window is already gone

    def release(self):
        """Stop listening and let the next launch have the name."""
        if self._quit_event:
            kernel32.SetEvent(self._quit_event)
        if self._thread is not None:
            self._thread.join(1)
            self._thread = None
        for handle in (self._show_event, self._quit_event, self._mutex):
            if handle:
                kernel32.CloseHandle(handle)
        self._show_event = self._quit_event = self._mutex = None


class HotkeyListener:
    """
    Owns one system-wide hotkey on a private thread.

    The hotkey works from any application, so Start/Stop no longer needs the
    window to be focused (or even visible). The thread does nothing but block in
    GetMessage, costing no CPU while idle; `on_press` is called on that thread,
    so the callback must hand the work back to the Tk thread itself.
    """

    def __init__(self, mods, vk, label, on_press):
        self.mods = mods
        self.vk = vk
        self.label = label          # human-readable, e.g. "Ctrl+Alt+S"
        self.on_press = on_press
        self.ok = False
        self.error = 0
        self._thread_id = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        """Register and begin listening. Returns True if the hotkey is ours."""
        self._thread.start()
        self._ready.wait(2)
        return self.ok

    def why_failed(self):
        if self.error == ERROR_HOTKEY_ALREADY_REGISTERED:
            return "another app already owns it"
        return f"error {self.error}" if self.error else "listener did not start"

    def _run(self):
        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(
            None, HOTKEY_ID, self.mods | MOD_NOREPEAT, self.vk
        ):
            self.error = ctypes.get_last_error()
            self._ready.set()
            return
        self.ok = True
        self._ready.set()
        msg = wt.MSG()
        try:
            # 0 means WM_QUIT (stop() posted it), -1 means the queue broke
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                    self.on_press()
        finally:
            user32.UnregisterHotKey(None, HOTKEY_ID)

    def stop(self):
        """Release the hotkey so it is not left held after we exit."""
        if self.ok and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(1)


class TrayIcon:
    """Native notification-area icon used while the Tk window is hidden."""

    def __init__(self, icon_path, on_open, on_exit):
        self.icon_path = icon_path
        self.on_open = on_open
        self.on_exit = on_exit
        self.ok = False
        self.error = 0
        self.failure = ""
        self._added = False
        self._class_registered = False
        self._hwnd = None
        self._hicon = None
        self._notify_data = None
        self._thread = None
        self._window_proc = None
        self._ready = threading.Event()
        self._class_name = f"TerminalAutoEnterTray_{os.getpid()}_{id(self)}"
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")

    def start(self):
        """Create the icon, returning False when Windows rejects it."""
        if self.ok:
            return True
        if self._thread is not None and self._thread.is_alive():
            return False
        self.error = 0
        self.failure = ""
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(2)
        return self.ok

    def why_failed(self):
        return self.failure or "icon did not start"

    def _record_failure(self, action):
        self.error = ctypes.get_last_error()
        suffix = f" (Windows error {self.error})" if self.error > 0 else ""
        self.failure = action + suffix

    def stop(self):
        """Remove the icon and stop its native message thread."""
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread is not None:
            self._thread.join(1)

    def _run(self):
        instance = kernel32.GetModuleHandleW(None)
        self._window_proc = WNDPROC(self._wnd_proc)
        window_class = WNDCLASSW(
            0, self._window_proc, 0, 0, instance,
            None, None, None, None, self._class_name,
        )
        try:
            if not user32.RegisterClassW(ctypes.byref(window_class)):
                self._record_failure("could not register the tray window")
                return
            self._class_registered = True
            self._hwnd = user32.CreateWindowExW(
                0, self._class_name, self._class_name, 0,
                0, 0, 0, 0, None, None, instance, None,
            )
            if not self._hwnd:
                self._record_failure("could not create the tray window")
                return
            if not self._load_icon():
                self._record_failure("could not load the app icon")
                return
            if not self._add_icon():
                self.failure = "Windows rejected the notification-area icon"
                return
            self.ok = True
            self._ready.set()
            self._pump_messages()
        finally:
            self.ok = False
            self._ready.set()
            self._cleanup(instance)

    def _load_icon(self):
        self._hicon = user32.LoadImageW(
            None, self.icon_path, IMAGE_ICON, 0, 0,
            LR_LOADFROMFILE | LR_DEFAULTSIZE,
        )
        if not self._hicon:
            return False
        self._notify_data = NOTIFYICONDATAW()
        self._notify_data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self._notify_data.hWnd = self._hwnd
        self._notify_data.uID = 1
        self._notify_data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self._notify_data.uCallbackMessage = WM_TRAYICON
        self._notify_data.hIcon = self._hicon
        self._notify_data.szTip = "Terminal Auto-Enter"
        return True

    def _add_icon(self):
        self._added = bool(
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._notify_data))
        )
        return self._added

    def _remove_icon(self):
        if self._added and self._notify_data is not None:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._notify_data))
            self._added = False

    def _pump_messages(self):
        message = wt.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def _wnd_proc(self, hwnd, message, wparam, lparam):
        if message == self._taskbar_created:
            self._added = False
            self._add_icon()
            return 0
        if message == WM_TRAYICON:
            self._on_tray_event(int(lparam) & 0xFFFF)
            return 0
        if message == WM_CLOSE:
            self._remove_icon()
            user32.DestroyWindow(hwnd)
            return 0
        if message == WM_DESTROY:
            self._hwnd = None
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _on_tray_event(self, notification):
        if notification == WM_LBUTTONUP:
            self.on_open()
        elif notification == WM_RBUTTONUP:
            self._show_menu()

    def _show_menu(self):
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        command = 0
        try:
            user32.AppendMenuW(menu, MF_STRING, TRAY_OPEN_ID,
                               "Open Terminal Auto-Enter")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, TRAY_EXIT_ID, "Exit")
            point = wt.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(self._hwnd)
            command = user32.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                point.x, point.y, 0, self._hwnd, None,
            )
            user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        if command == TRAY_OPEN_ID:
            self.on_open()
        elif command == TRAY_EXIT_ID:
            self.on_exit()

    def _cleanup(self, instance):
        self._remove_icon()
        if self._hwnd:
            user32.DestroyWindow(self._hwnd)
            self._hwnd = None
        if self._hicon:
            user32.DestroyIcon(self._hicon)
            self._hicon = None
        if self._class_registered:
            user32.UnregisterClassW(self._class_name, instance)
            self._class_registered = False


# ---------------------------------------------------------------------------
# GUI  —  modern dark theme
# ---------------------------------------------------------------------------
BG = "#0D1117"        # window background
PANEL = "#161B22"     # raised panels (log, entry)
LIST_BG = "#11161D"   # terminal list background
BORDER = "#30363D"
HOVER = "#21262D"
FG = "#E6EDF3"        # primary text
MUTED = "#8B949E"     # secondary text
GREEN = "#3ECF8E"     # accent / Start / running
GREEN_D = "#33B77C"
BLUE = "#58A6FF"
RED = "#F85149"       # Stop
RED_D = "#DA3A32"
SEL_BG = "#183D2C"    # selected row (green tint = "will be fed")
SEL_FG = "#56E0A0"

FONT_UI = ("Segoe UI", 10)
FONT_SEMI = ("Segoe UI Semibold", 10)
FONT_TITLE = ("Segoe UI Semibold", 15)
FONT_SUB = ("Segoe UI", 9)
FONT_MONO = ("Consolas", 9)
class Toast:
    """
    Notification card, shaped like a native Windows 11 notification: a quiet dark
    surface, the app badge on the left, and a name / headline / detail stack, with
    a thin progress track counting the card out. It slides in from the right on an
    eased curve, holds, then slides back out.

    Everything is drawn as straight edges, text, or a pre-blended bitmap, because
    the Tk canvas has no anti-aliasing: a drawn curve is a staircase. The one
    curve on the card, its corner radius, belongs to DWM (see round_window), and
    the status light is a bitmap (see aa_disc).

    Built once, mapped once, and reused: a burst of hotkey presses re-uses the
    same window instead of stacking, and showing it again is only a move plus an
    opacity change. That last part is not just an optimization. Mapping a window
    is what activates it, and WS_EX_NOACTIVATE does not stop Tk's deiconify from
    taking the foreground the first time this process asks for it, which would
    swallow whatever the user was typing. So the card is mapped up front, while
    the app is starting and focus is already ours, then parked off-screen at zero
    opacity between notifications. It never takes focus and never shows in the
    taskbar or Alt-Tab, so it cannot interrupt what you are doing, which is the
    entire point of this app.
    """

    WIDTH = 384
    HEIGHT = 100
    # What DWM rounds a window to. Used for the Windows 10 fallback region, and
    # to keep drawn edges clear of the curve, so nothing is cut mid-line.
    RADIUS = 8
    MARGIN = 16
    SLIDE = 40          # travel of the slide-in, px
    HOLD_MS = 2900
    IN_MS = 320
    OUT_MS = 200
    FRAME_MS = 16       # ~60fps

    # vertical rhythm, in design px: centre line of each text row, then the
    # progress track's top edge
    Y_NAME = 22
    Y_TITLE = 47
    Y_DETAIL = 69
    Y_TRACK = 86
    TRACK_H = 3

    SURFACE_TOP = "#242A33"
    SURFACE_BOTTOM = "#1A1E25"
    RIM = "#39414F"     # 1px top highlight, so the card has an edge not a seam
    TRACK = "#2C333F"   # unfilled part of the progress line
    T_NAME = "#9BA5B4"
    T_TITLE = "#F5F7FA"
    T_DETAIL = "#AFB8C4"

    def __init__(self, root):
        self.root = root
        self.win = None
        self.canvas = None
        self.icon = None
        self.dots = {}   # accent colour -> anti-aliased status light
        self.ids = {}
        self.x_end = 0
        self.y = 0
        self.bar = (0, 0)  # progress track, (x_left, x_right) in device px
        self._jobs = []

    # device-pixel dimensions, resolved late so display scaling is known
    @property
    def W(self):
        return px(self.WIDTH)

    @property
    def H(self):
        return px(self.HEIGHT)

    # -- public -------------------------------------------------------------
    def prepare(self):
        """Build and map the card ahead of the first notification. Call this while
        the app is starting: see the note on activation in the class docstring."""
        if self.win is None:
            self._build()

    def show(self, title, detail, accent=None):
        accent = accent or GREEN
        self.prepare()
        self._cancel()
        self.canvas.itemconfigure(self.ids["title"], text=title)
        self.canvas.itemconfigure(self.ids["detail"], text=detail)
        self.canvas.itemconfigure(self.ids["dot"], image=self._dot(accent))
        self.canvas.itemconfigure(self.ids["fill"], fill=accent)
        self._set_progress(1.0)

        # recomputed every time, so the card follows a resolution or taskbar
        # change without being rebuilt
        _l, _t, right, bottom = work_area()
        self.x_end = right - self.W - px(self.MARGIN)
        self.y = bottom - self.H - px(self.MARGIN)
        self._place(self.x_end + px(self.SLIDE))
        self.win.attributes("-topmost", True)
        self._slide_in()

    def hide(self):
        self._cancel()
        if self.win is not None:
            self.win.attributes("-alpha", 0.0)
            self._place(self._park_x())

    def _park_x(self):
        """Somewhere the parked card cannot be seen. Measured from the left edge
        of the virtual desktop rather than hardcoded: with a monitor placed left of
        the primary one, that edge is already thousands of pixels negative, and a
        fixed offset would land the card on it."""
        return user32.GetSystemMetrics(SM_XVIRTUALSCREEN) - self.W - px(200)

    def _place(self, x):
        """Move the card. The window stays mapped throughout, so this never
        activates it. A negative x keeps its leading '+': in Tk geometry "-100"
        means an offset from the right edge of the screen instead."""
        self.win.geometry(f"{self.W}x{self.H}+{x}+{self.y}")

    def destroy(self):
        self._cancel()
        if self.win is not None:
            self.win.destroy()
            self.win = None

    # -- construction -------------------------------------------------------
    def _surface_at(self, y):
        """The card's background colour on device row y."""
        t = (y / max(1, self.H - 1)) ** 0.85
        return mix(self.SURFACE_TOP, self.SURFACE_BOTTOM, t)

    def _badge(self):
        """The icon rendition closest to the size we need, drawn at its native
        resolution: scaling a bitmap is exactly what makes a card look cheap."""
        target = px(40)
        best = None
        for size in (40, 64):
            try:
                img = tk.PhotoImage(
                    file=resource_path("assets", f"icon_{size}.png"))
            except Exception:
                continue
            if best is None or abs(size - target) < abs(best[0] - target):
                best = (size, img)
        return best[1] if best else None

    def _dot(self, accent):
        """Status light for one accent colour, rendered once and kept. A live
        reference is required: Tk discards an image the moment it is unreferenced,
        and the canvas is left showing nothing."""
        if accent not in self.dots:
            d = px(8)
            top = px(self.Y_NAME) - d // 2
            self.dots[accent] = aa_disc(
                d, accent, lambda y: self._surface_at(top + y))
        return self.dots[accent]

    def _build(self):
        face = pick_font("Segoe UI Variable Text", "Segoe UI")
        face_semi = pick_font("Segoe UI Variable Display Semib",
                              "Segoe UI Semibold", "Segoe UI")
        w, h, radius = self.W, self.H, px(self.RADIUS)

        win = tk.Toplevel(self.root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.0)
        win.geometry(f"{w}x{h}+{self._park_x()}+0")

        c = tk.Canvas(win, width=w, height=h, bd=0,
                      highlightthickness=0, bg=self.SURFACE_BOTTOM)
        c.pack(fill="both", expand=True)
        self.canvas = c

        # dark surface, lifted very slightly at the top so the card has depth
        # without reading as a gradient
        for y in range(h):
            c.create_line(0, y, w, y, fill=self._surface_at(y))
        # highlight stops short of the corners, so DWM's curve never cuts it
        c.create_line(radius, 0, w - radius, 0, fill=self.RIM)

        # the badge is drawn at whatever native size is closest, so the text
        # column is placed off its real width rather than an assumed one
        self.icon = self._badge()
        icon_w = self.icon.width() if self.icon is not None else px(40)
        icon_x = px(18) + icon_w // 2
        if self.icon is not None:
            c.create_image(icon_x, px(48), image=self.icon)

        left = icon_x + icon_w // 2 + px(16)
        self.ids["dot"] = c.create_image(left, px(self.Y_NAME), anchor="w",
                                        image=self._dot(GREEN))
        c.create_text(left + px(14), px(self.Y_NAME), anchor="w",
                      text="Terminal Auto-Enter", fill=self.T_NAME,
                      font=(face, 8))
        self.ids["title"] = c.create_text(left, px(self.Y_TITLE), anchor="w",
                                         text="", fill=self.T_TITLE,
                                         font=(face_semi, 12))
        self.ids["detail"] = c.create_text(left, px(self.Y_DETAIL), anchor="w",
                                          text="", fill=self.T_DETAIL,
                                          font=(face, 9))

        # progress track: inset and aligned with the text column, rather than
        # bleeding into the corners where the curve would clip it
        self.bar = (left, w - px(18))
        top, bot = self._track_y()
        c.create_rectangle(self.bar[0], top, self.bar[1], bot,
                           fill=self.TRACK, outline="")
        self.ids["fill"] = c.create_rectangle(self.bar[0], top, self.bar[1], bot,
                                             fill=GREEN, outline="")

        c.bind("<Button-1>", lambda _e: self.hide())

        win.update_idletasks()
        hwnd = frame_hwnd(win)
        make_unfocusable(hwnd)
        round_window(hwnd, w, h, radius)
        self.win = win
        # map it now, off-screen and fully transparent, and leave it mapped: from
        # here on showing the card is only a move and an opacity change
        win.deiconify()
        win.attributes("-topmost", True)

    def _track_y(self):
        """Top and bottom edge of the progress track, in device px."""
        top = px(self.Y_TRACK)
        return top, top + max(2, px(self.TRACK_H))

    def _set_progress(self, fraction):
        """Shrink the accent fill from the right, fraction running 1 -> 0."""
        x0, x1 = self.bar
        top, bot = self._track_y()
        self.canvas.coords(self.ids["fill"], x0, top,
                           x0 + (x1 - x0) * max(0.0, fraction), bot)

    # -- animation ----------------------------------------------------------
    @staticmethod
    def _ease_out(t):
        return 1 - (1 - t) ** 3

    def _steps(self, ms):
        return max(5, ms // self.FRAME_MS)

    def _slide_in(self):
        steps = self._steps(self.IN_MS)

        def tick(i=1):
            if self.win is None:
                return
            t = self._ease_out(i / steps)
            self._place(int(self.x_end + px(self.SLIDE) * (1 - t)))
            # settles at fully opaque: any residual translucency blends the
            # backdrop into the glyphs and costs the text its sharpness
            self.win.attributes("-alpha", min(1.0, t * 1.6))
            if i < steps:
                self._later(self.FRAME_MS, lambda: tick(i + 1))
            else:
                self.win.attributes("-alpha", 1.0)
                self._run_timer()

        tick()

    def _run_timer(self):
        steps = max(8, self.HOLD_MS // 40)

        def tick(i=1):
            if self.win is None:
                return
            self._set_progress(1 - i / steps)
            if i < steps:
                self._later(40, lambda: tick(i + 1))
            else:
                self._slide_out()

        tick()

    def _slide_out(self):
        steps = self._steps(self.OUT_MS)

        def tick(i=1):
            if self.win is None:
                return
            t = i / steps
            self._place(int(self.x_end + px(self.SLIDE) * 0.7 * t))
            self.win.attributes("-alpha", 1.0 - t)
            if i < steps:
                self._later(self.FRAME_MS, lambda: tick(i + 1))
            else:
                self.hide()

        tick()

    # -- scheduling ---------------------------------------------------------
    def _later(self, ms, fn):
        self._jobs.append(self.root.after(ms, fn))

    def _cancel(self):
        for job in self._jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._jobs.clear()


class UpdateDialog:
    """"A new version is out, want it?" in one window.

    It owns the whole update, question then download then handover, because the
    user should not have to find a second window to see how it is going. The
    download runs on a worker thread and every widget touch is bounced back to
    the Tk thread through root.after.
    """

    WIDTH = 460
    NOTES_LINES = 9      # release notes box, at most
    MIN_NOTES_LINES = 4  # and at least

    def __init__(self, app, release):
        self.app = app
        self.release = release
        self.cancel_evt = threading.Event()
        self.downloading = False
        self.can_install = installed_by_setup() and bool(release["asset_url"])

        root = app.root
        self.win = tk.Toplevel(root)
        self.win.withdraw()
        self.win.title("Update available")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        try:
            self.win.iconbitmap(resource_path("assets", "icon.ico"))
        except Exception:
            pass
        # transient() ties the dialog to the main window, which also hides it
        # whenever that window is hidden. In the tray the app has no window to
        # tie to, and the update prompt still has to be visible.
        if root.state() != "withdrawn":
            self.win.transient(root)
        self.win.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.win.bind("<Escape>", lambda _e: self.dismiss())

        self._build()
        self.win.update_idletasks()
        self._centre_on_app()
        dark_titlebar(self.win)   # before the window is mapped, so no repaint
        self.win.deiconify()
        self.win.lift()
        self.win.grab_set()
        self.win.focus_force()

    # -- layout ---------------------------------------------------------------
    def _build(self):
        pad = px(22)
        body = ttk.Frame(self.win, style="TFrame")
        body.pack(fill="both", expand=True, padx=pad, pady=pad)
        body.configure(width=px(self.WIDTH))

        ttk.Label(body, text="Update available", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            body,
            text=(f"Terminal Auto-Enter {self.release['version']} is out. "
                  f"You have {APP_VERSION}."),
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(px(4), px(0)))

        notes = self.release["notes"] or "No release notes were published."
        frame = tk.Frame(body, bg=PANEL, highlightbackground=BORDER,
                         highlightthickness=1, bd=0)
        frame.pack(fill="both", expand=True, pady=(px(14), px(0)))
        # Short notes get a short box: an empty half-window of grey reads as
        # something failing to load.
        lines = max(self.MIN_NOTES_LINES,
                    min(self.NOTES_LINES, notes.count("\n") + 2))
        text = tk.Text(frame, height=lines, width=px(self.WIDTH) // px(8),
                       wrap="word", bg=PANEL, fg=MUTED, font=FONT_MONO, bd=0,
                       highlightthickness=0, relief="flat",
                       padx=px(10), pady=px(8))
        text.insert("1.0", notes)
        text.config(state="disabled")
        text.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(frame, style="Vertical.TScrollbar", command=text.yview)
        bar.pack(side="right", fill="y")
        text.config(yscrollcommand=bar.set)

        # Progress and status live in their own strip above the buttons, packed
        # empty now so that showing them later cannot reshuffle the row order.
        strip = ttk.Frame(body, style="TFrame")
        strip.pack(fill="x")
        self.progress = ttk.Progressbar(strip, style="Update.Horizontal.TProgressbar",
                                        mode="determinate", maximum=1000)
        self.status = ttk.Label(strip, text="", style="Sub.TLabel",
                                wraplength=px(self.WIDTH))

        if not self.can_install:
            self.status.pack(anchor="w", pady=(px(12), px(0)))
            self.status.config(
                text="This copy was not installed by the setup program, "
                     "so the download page opens instead."
            )

        row = ttk.Frame(body, style="TFrame")
        row.pack(fill="x", pady=(px(16), px(0)))
        self.skip_var = tk.BooleanVar(value=False)
        self.skip_box = ttk.Checkbutton(row, text="Skip this version",
                                        variable=self.skip_var,
                                        style="Switch.TCheckbutton")
        self.skip_box.pack(side="left")

        label = "↓  Update now" if self.can_install else "→  Open download page"
        self.go_btn = ttk.Button(row, text=label, style="Accent.TButton",
                                 command=self.start)
        self.go_btn.pack(side="right")
        self.later_btn = ttk.Button(row, text="Later", style="Ghost.TButton",
                                    command=self.dismiss)
        self.later_btn.pack(side="right", padx=(px(0), px(10)))

    def _centre_on_app(self):
        root = self.app.root
        w, h = self.win.winfo_width(), self.win.winfo_height()
        if root.state() == "withdrawn":
            wl, wt, wr, wb = work_area()
            x, y = (wl + wr - w) // 2, (wt + wb - h) // 2
        else:
            x = root.winfo_rootx() + (root.winfo_width() - w) // 2
            y = root.winfo_rooty() + (root.winfo_height() - h) // 3
        self.win.geometry(f"+{max(0, x)}+{max(0, y)}")

    # -- actions --------------------------------------------------------------
    def start(self):
        if self.downloading:
            return
        if not self.can_install:
            webbrowser.open(self.release["page_url"])
            self.app.log_msg("Opened the download page for "
                             f"v{self.release['version']}.")
            self.close()
            return

        self.downloading = True
        self.cancel_evt.clear()   # a cancelled first try must not kill the retry
        self.skip_var.set(False)
        self.skip_box.state(["disabled"])
        self.go_btn.state(["disabled"])
        self.later_btn.config(text="Cancel", command=self.cancel)
        self.progress.pack(fill="x", pady=(px(16), px(6)))
        self.status.pack(anchor="w")
        self._say("Downloading the installer...")
        threading.Thread(target=self._download, daemon=True).start()

    def cancel(self):
        if not self.downloading:
            self.dismiss()
            return
        self.cancel_evt.set()
        self.later_btn.state(["disabled"])
        self._say("Cancelling...")

    def dismiss(self):
        """Closed without updating. A ticked box means do not ask about this
        version again, and only about this one."""
        if self.downloading:
            self.cancel()
            return
        if self.skip_var.get():
            setting_write(SKIPPED_VERSION_VALUE, self.release["version"])
            self.app.log_msg(f"Skipping v{self.release['version']}.")
        self.close()

    def close(self):
        self.app.update_dialog = None
        try:
            self.win.grab_release()
            self.win.destroy()
        except tk.TclError:
            pass

    # -- worker ---------------------------------------------------------------
    def _download(self):
        target = os.path.join(
            tempfile.gettempdir(),
            self.release["asset_name"]
            or f"TerminalAutoEnter-Setup-{self.release['version']}.exe",
        )
        try:
            download_installer(self.release["asset_url"], target,
                               on_progress=self._progress, cancel=self.cancel_evt)
        except UpdateCancelled:
            self._post(self._cancelled, target)
            return
        except Exception as error:                     # network, disk, anything
            self._post(self._failed, error)
            return
        self._post(self._ready, target)

    def _progress(self, done, total):
        share = done / total if total else 0
        megabytes = f"{done / 1048576:.1f} MB"
        if total:
            text = f"Downloading... {megabytes} of {total / 1048576:.1f} MB"
        else:
            text = f"Downloading... {megabytes}"
        self._post(self._show_progress, share, text)

    def _post(self, fn, *args):
        """Run fn on the Tk thread, unless the window is already gone."""
        try:
            self.win.after(0, fn, *args)
        except (tk.TclError, RuntimeError):
            pass

    def _show_progress(self, share, text):
        if not self._alive():
            return
        self.progress["value"] = int(share * 1000)
        self._say(text)

    def _cancelled(self, target):
        _discard(target)
        if not self._alive():
            return
        self.downloading = False
        self.app.log_msg("Update cancelled.")
        self.close()

    def _failed(self, error):
        if not self._alive():
            return
        self.downloading = False
        reason = describe_error(error)
        self.app.log_msg(f"⚠ Update download failed: {reason}.")
        self.progress.pack_forget()
        self._say(f"Download failed: {reason}. You can retry, or use the page.")
        self.skip_box.state(["!disabled"])
        self.go_btn.state(["!disabled"])
        self.later_btn.config(text="Later", command=self.dismiss)
        self.later_btn.state(["!disabled"])

    def _ready(self, target):
        if not self._alive():
            _discard(target)
            return
        self.progress["value"] = 1000
        self._say("Starting the installer. The app will close and come back.")
        self.win.update_idletasks()
        self.app.install_update(self.release, target)

    def _say(self, text):
        self.status.config(text=text)

    def _alive(self):
        return bool(self.win.winfo_exists()) and not self.app.closing


def _discard(path):
    try:
        os.remove(path)
    except OSError:
        pass


class PetSettingsDialog:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.title("Pet Settings")
        self.win.configure(bg=BG)
        self.win.resizable(False, False)
        if app.root.state() != "withdrawn":
            self.win.transient(app.root)
        self.win.protocol("WM_DELETE_WINDOW", self.dismiss)
        self.win.bind("<Escape>", lambda _e: self.dismiss())
        try:
            self.win.iconbitmap(resource_path("assets", "icon.ico"))
        except Exception:
            pass
        self._build()
        self.win.update_idletasks()
        self._centre_on_app()
        dark_titlebar(self.win)
        self.win.grab_set()
        self.win.focus_force()

    def _centre_on_app(self):
        root = self.app.root
        
        # Lock the window size so it doesn't jitter
        width, height = px(480), px(560)
        
        if root.state() == "withdrawn":
            wl, wt, wr, wb = work_area()
            x, y = (wl + wr - width) // 2, (wt + wb - height) // 2
        else:
            x = root.winfo_rootx() + (root.winfo_width() - width) // 2
            y = root.winfo_rooty() + (root.winfo_height() - height) // 3
        self.win.geometry(f"{width}x{height}+{max(0, x)}+{max(0, y)}")

    def _build(self):
        pad = px(28)
        body = ttk.Frame(self.win, style="TFrame")
        body.pack(fill="both", expand=True, padx=pad, pady=pad)
        
        header_row = ttk.Frame(body, style="TFrame")
        header_row.pack(fill="x", pady=(0, px(24)))
        
        title_frame = ttk.Frame(header_row, style="TFrame")
        title_frame.pack(side="left")
        ttk.Label(title_frame, text="Pet Settings", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title_frame, text="Customize your floating companion.", style="Sub.TLabel").pack(anchor="w", pady=(px(2), 0))
        
        self.preview_canvas = tk.Canvas(header_row, width=64, height=64, bg=BG, highlightthickness=0)
        self.preview_canvas.pack(side="right")
        self.preview_img = None
        
        # 1. Size Selection
        size_row = ttk.Frame(body, style="TFrame")
        size_row.pack(fill="x", pady=(0, px(20)))
        ttk.Label(size_row, text="Size", style="Head.TLabel").pack(anchor="w", pady=(0, px(8)))
        
        btn_frame = ttk.Frame(size_row, style="TFrame")
        btn_frame.pack(anchor="w")
        self.size_var = tk.StringVar(value=setting_read(PET_SIZE_VALUE, "Medium"))
        self.size_btns = {}
        for s in ("Small", "Medium", "Large"):
            btn = ttk.Button(btn_frame, text=s, style="Ghost.TButton", width=12, command=lambda val=s: self._set_size(val))
            btn.pack(side="left", padx=(0, px(8)))
            self.size_btns[s] = btn
        self._update_size_btns()
        
        # 2. Idle Opacity
        op_row = ttk.Frame(body, style="TFrame")
        op_row.pack(fill="x", pady=(0, px(20)))
        
        op_header = ttk.Frame(op_row, style="TFrame")
        op_header.pack(fill="x", pady=(0, px(6)))
        ttk.Label(op_header, text="Idle Opacity", style="Head.TLabel").pack(side="left")
        self.op_pct_lbl = ttk.Label(op_header, text="100%", style="Sub.TLabel")
        self.op_pct_lbl.pack(side="right")
        
        try:
            op = int(setting_read(PET_IDLE_OPACITY_VALUE, 100))
        except (TypeError, ValueError):
            op = 100
        self.opacity_var = tk.IntVar(value=op)
        
        scale = ttk.Scale(op_row, from_=10, to=100, variable=self.opacity_var, orient="horizontal", command=self._on_opacity_change)
        scale.pack(fill="x")
        self._on_opacity_change(op)
        
        ttk.Label(op_row, text="Makes the pet transparent when stopped.", style="Sub.TLabel").pack(anchor="w", pady=(px(4), 0))
        
        # 3. Custom Image
        img_row = ttk.Frame(body, style="TFrame")
        img_row.pack(fill="x", pady=(0, px(20)))
        ttk.Label(img_row, text="Custom Image", style="Head.TLabel").pack(anchor="w", pady=(0, px(8)))
        
        img_ctrls = ttk.Frame(img_row, style="TFrame")
        img_ctrls.pack(fill="x")
        
        self.image_var = tk.StringVar(value=setting_read(PET_IMAGE_PATH_VALUE, ""))
        self.img_btn = ttk.Button(img_ctrls, text="Browse...", style="Ghost.TButton", command=self._browse_image)
        self.img_btn.pack(side="left")
        self.img_clear_btn = ttk.Button(img_ctrls, text="✕", style="GhostDanger.TButton", width=3, command=self._clear_image)
        self.img_clear_btn.pack(side="left", padx=(px(6), 0))
        
        self.img_lbl = ttk.Label(img_ctrls, text="Default", style="Sub.TLabel")
        self.img_lbl.pack(side="left", padx=(px(12), 0))
        self._update_img_lbl()
        
        # 4. Lock Position
        lock_row = ttk.Frame(body, style="TFrame")
        lock_row.pack(fill="x", pady=(0, px(24)))
        try:
            locked = int(setting_read(PET_LOCKED_VALUE, 0)) == 1
        except (TypeError, ValueError):
            locked = False
        self.locked_var = tk.BooleanVar(value=locked)
        ttk.Checkbutton(lock_row, text="Lock position (prevent dragging)", variable=self.locked_var, style="Switch.TCheckbutton").pack(anchor="w")

        # Buttons
        btns = ttk.Frame(body, style="TFrame")
        btns.pack(fill="x")
        ttk.Button(btns, text="Save Settings", style="Accent.TButton", command=self.save).pack(side="right")
        ttk.Button(btns, text="Cancel", style="Ghost.TButton", command=self.dismiss).pack(side="right", padx=(0, px(10)))
        
        self._update_preview()

    def _update_preview(self, *_args):
        size_str = self.size_var.get()
        size = 32 if size_str == "Small" else 64 if size_str == "Large" else 48
        
        self.preview_canvas.delete("all")
        
        img_path = self.image_var.get()
        if not img_path or not os.path.exists(img_path):
            img_path = resource_path("assets", f"icon_{size}.png")
            if not os.path.exists(img_path):
                img_path = resource_path("assets", "icon_40.png")
                
        try:
            self.preview_img = tk.PhotoImage(file=img_path)
            self.preview_canvas.create_image(32, 32, image=self.preview_img)
        except Exception:
            self.preview_img = None
            self.preview_canvas.create_oval(32 - size//2 + 4, 32 - size//2 + 4, 32 + size//2 - 4, 32 + size//2 - 4, fill=PANEL, outline=BORDER)
            
        ds = max(8, size // 4)
        dot_x = 32 + size//2 - ds - 2
        dot_y = 32 + size//2 - ds - 2
        dot_color = GREEN if self.app.running else RED
        self.preview_canvas.create_oval(dot_x, dot_y, dot_x + ds, dot_y + ds, fill=dot_color, outline=BG, width=max(1, size//24))

    def _set_size(self, val):
        self.size_var.set(val)
        self._update_size_btns()
        self._update_preview()
        
    def _update_size_btns(self):
        val = self.size_var.get()
        for s, btn in self.size_btns.items():
            if s == val:
                btn.config(text=f" ✓  {s} ", style="Accent.TButton")
            else:
                btn.config(text=f" {s} ", style="Ghost.TButton")
                
    def _on_opacity_change(self, val):
        try:
            pct = int(float(val))
            self.op_pct_lbl.config(text=f"{pct}%")
            # Live preview on the real pet
            if self.app.pet and self.app.pet.win.winfo_exists():
                self.app.pet.win.attributes("-alpha", pct / 100.0)
        except:
            pass

    def _browse_image(self):
        path = filedialog.askopenfilename(
            parent=self.win,
            title="Select Pet Image",
            filetypes=[("Image Files", "*.png;*.gif"), ("All Files", "*.*")]
        )
        if path:
            self.image_var.set(path)
            self._update_img_lbl()
            
    def _clear_image(self):
        self.image_var.set("")
        self._update_img_lbl()
        
    def _update_img_lbl(self):
        path = self.image_var.get()
        if not path:
            self.img_lbl.config(text="Default app icon")
            self.img_clear_btn.pack_forget()
        else:
            filename = os.path.basename(path)
            self.img_lbl.config(text=f"...{filename[-20:]}" if len(filename) > 20 else filename)
            self.img_clear_btn.pack(side="left", padx=(px(6), 0), after=self.img_btn)
        self._update_preview()

    def save(self):
        setting_write(PET_SIZE_VALUE, self.size_var.get())
        setting_write(PET_IDLE_OPACITY_VALUE, self.opacity_var.get())
        setting_write(PET_LOCKED_VALUE, 1 if self.locked_var.get() else 0)
        setting_write(PET_IMAGE_PATH_VALUE, self.image_var.get())
        
        self.app.pet.refresh_settings()
        self.app.log_msg("Pet settings saved.")
        self.dismiss()

    def dismiss(self):
        # Revert live preview if canceled
        if self.app.pet and self.app.pet.win.winfo_exists():
            self.app.pet.refresh_settings()
        if hasattr(self.app, 'pet_settings_dialog') and self.app.pet_settings_dialog == self:
            self.app.pet_settings_dialog = None
        self.win.grab_release()
        self.win.destroy()


class StatusPet:
    def __init__(self, app):
        self.app = app
        self.win = tk.Toplevel(app.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        
        # Transparent background trick for Windows
        TRANS_COLOR = "#012345"
        try:
            self.win.attributes("-transparentcolor", TRANS_COLOR)
        except tk.TclError:
            pass # fallback if not supported
        self.win.config(bg=TRANS_COLOR)
        
        self.canvas = tk.Canvas(self.win, bg=TRANS_COLOR, highlightthickness=0)
        self.canvas.pack()
        
        self.dot_id = None
        self.image_id = None
        self.icon_img = None
        
        self.x = 0
        self.y = 0
        self.visible = False
        self.locked = False
        self.idle_opacity = 1.0
        self.size = 48
        
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_drag)
        self.canvas.bind("<Double-Button-1>", self.on_double_click)
        
        self._place_initial()
        self.refresh_settings()
        
    def _place_initial(self):
        wl, wt, wr, wb = work_area()
        # Place it near the bottom right by default
        x = wr - px(100)
        y = wb - px(150)
        self.win.geometry(f"+{max(0, x)}+{max(0, y)}")

    def refresh_settings(self):
        size_str = setting_read(PET_SIZE_VALUE, "Medium")
        if size_str == "Small":
            self.size = 32
        elif size_str == "Large":
            self.size = 64
        else:
            self.size = 48
            
        self.canvas.config(width=self.size, height=self.size)
        
        try:
            self.locked = int(setting_read(PET_LOCKED_VALUE, 0)) == 1
        except (TypeError, ValueError):
            self.locked = False
            
        try:
            self.idle_opacity = max(10, min(100, int(setting_read(PET_IDLE_OPACITY_VALUE, 100)))) / 100.0
        except (TypeError, ValueError):
            self.idle_opacity = 1.0
            
        img_path = setting_read(PET_IMAGE_PATH_VALUE, "")
        if not img_path or not os.path.exists(img_path):
            img_path = resource_path("assets", f"icon_{self.size}.png")
            if not os.path.exists(img_path):
                img_path = resource_path("assets", "icon_40.png")
            
        try:
            self.icon_img = tk.PhotoImage(file=img_path)
        except Exception:
            self.icon_img = None
            
        self.canvas.delete("all")
        if self.icon_img:
            self.image_id = self.canvas.create_image(self.size//2, self.size//2, image=self.icon_img)
        else:
            self.canvas.create_oval(4, 4, self.size-4, self.size-4, fill=PANEL, outline=BORDER)
            
        ds = max(8, self.size // 4)
        self.dot_id = self.canvas.create_oval(self.size - ds - 2, self.size - ds - 2, self.size - 2, self.size - 2, fill=RED, outline=BG, width=max(1, self.size//24))
        
        self.set_status(self.app.running)

    def on_press(self, event):
        self.x = event.x
        self.y = event.y

    def on_drag(self, event):
        if self.locked:
            return
        dx = event.x - self.x
        dy = event.y - self.y
        x = self.win.winfo_x() + dx
        y = self.win.winfo_y() + dy
        self.win.geometry(f"+{x}+{y}")
        
    def on_double_click(self, event):
        self.app.toggle()
        
    def set_status(self, running):
        color = GREEN if running else RED
        # Delete and recreate the dot instead of itemconfig: the Windows
        # -transparentcolor layered window does not redraw when a canvas
        # item's fill is changed in place, so the dot appears stuck.
        if self.dot_id:
            self.canvas.delete(self.dot_id)
        ds = max(8, self.size // 4)
        self.dot_id = self.canvas.create_oval(
            self.size - ds - 2, self.size - ds - 2,
            self.size - 2, self.size - 2,
            fill=color, outline=BG, width=max(1, self.size // 24),
        )
        self.canvas.update_idletasks()
        opacity = 1.0 if running else self.idle_opacity
        self.win.attributes("-alpha", opacity)
        
    def toggle_visibility(self, visible):
        self.visible = visible
        if visible:
            self.win.deiconify()
        else:
            self.win.withdraw()
            
    def destroy(self):
        self.win.destroy()


class App:
    def __init__(self, root, start_hidden=False, instance=None):
        self.root = root
        self.instance = instance
        self.closing = False
        self.running = False
        self.worker = None
        self.stop_evt = threading.Event()
        self.all_targets = []  # everything found, tabs and sub-shells
        self.targets = []      # the filtered rows currently in the tree
        self.by_pid = {}       # pid -> target, for the rows in the tree
        self.checked = set()   # pids ticked for feeding, the real selection
        self.active = []       # (pid, label, kind) currently being fed
        self.interval_used = 0.0
        self.typing_pause_shown = False  # status line currently shows a hold
        # read by the worker thread; a float swap is atomic, so no lock needed
        self.typing_grace_seconds = stored_typing_grace()
        try:
            self.typing_guard_enabled = int(
                setting_read(PAUSE_WHILE_TYPING_VALUE, 1)
            ) == 1
        except (TypeError, ValueError):
            self.typing_guard_enabled = True
        self.update_dialog = None
        self.update_busy = False
        self.tray = TrayIcon(
            resource_path("assets", "icon.ico"),
            self._on_tray_open,
            self._on_tray_exit,
        )

        global SCALE
        SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)

        # after SCALE, because the card sizes itself from it
        self.toast = Toast(root)

        # Pet
        self.pet = StatusPet(self)
        try:
            self.pet_enabled = int(setting_read(SHOW_PET_VALUE, 1)) == 1
        except (TypeError, ValueError):
            self.pet_enabled = True
        self.pet.toggle_visibility(self.pet_enabled)

        root.title("Terminal Auto-Enter")
        if start_hidden:
            root.withdraw()
        # Fit the work area: at 125% the old fixed 884 was taller than the
        # screen, which pushed the Activity log off the bottom edge.
        wl, wt, wr, wb = work_area()
        width = min(px(980), wr - wl - px(24))
        height = min(px(884), wb - wt - px(24))
        root.geometry(f"{width}x{height}")
        root.minsize(min(px(920), width), min(px(700), height))
        root.configure(bg=BG)
        try:
            root.iconbitmap(resource_path("assets", "icon.ico"))
        except Exception:
            pass
        self._build_style()

        # ---- Header ----
        header = ttk.Frame(root, style="TFrame")
        header.pack(fill="x", padx=px(20), pady=(px(18), px(12)))
        self.logo_img = None
        try:
            self.logo_img = tk.PhotoImage(file=resource_path("assets", "icon_40.png"))
            ttk.Label(header, image=self.logo_img, style="TLabel").pack(side="left")
        except Exception:
            pass
        titlebox = ttk.Frame(header, style="TFrame")
        titlebox.pack(side="left", padx=(px(14), px(0)))
        ttk.Label(titlebox, text="Terminal Auto-Enter",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(titlebox,
                  text="Auto-press Enter in your terminals, zero interruption",
                  style="Sub.TLabel").pack(anchor="w", pady=(px(1), px(0)))

        updates = ttk.Frame(header, style="TFrame")
        updates.pack(side="right")
        self.update_btn = ttk.Button(
            updates, text="↑  Check for updates", style="Ghost.TButton",
            command=lambda: self.check_for_updates(manual=True),
        )
        self.update_btn.pack(anchor="e")
        under = ttk.Frame(updates, style="TFrame")
        under.pack(anchor="e", pady=(px(5), px(0)))
        ttk.Label(under, text=f"v{APP_VERSION}", style="Sub.TLabel").pack(side="left")
        self.autocheck_var = tk.BooleanVar(value=auto_check_enabled())
        ttk.Checkbutton(under, text="check automatically",
                        variable=self.autocheck_var, style="Switch.TCheckbutton",
                        command=self.toggle_auto_check).pack(side="left",
                                                             padx=(px(12), px(0)))

        tk.Frame(root, bg=BORDER, height=1).pack(fill="x")

        # ---- Activity (packed bottom-up so it never gets clipped) ----
        act = ttk.Frame(root, style="TFrame")
        act.pack(side="bottom", fill="x", padx=px(20), pady=(px(0), px(16)))
        ttk.Label(act, text="Activity", style="Head.TLabel").pack(anchor="w",
                                                                  pady=(px(0), px(6)))
        logframe = tk.Frame(act, bg=PANEL, highlightbackground=BORDER,
                            highlightthickness=1, bd=0)
        logframe.pack(fill="both", expand=True)
        self.log = tk.Text(logframe, height=5, state="disabled", wrap="word",
                           bg=PANEL, fg=MUTED, font=FONT_MONO, bd=0,
                           highlightthickness=0, relief="flat", padx=px(10), pady=px(8))
        self.log.pack(fill="both", expand=True)

        # ---- Action bar ----
        action = ttk.Frame(root, style="TFrame")
        action.pack(side="bottom", fill="x", padx=px(20), pady=(px(16), px(10)))
        self.start_btn = ttk.Button(action, text="▶  Start",
                                    style="Accent.TButton", command=self.toggle)
        self.start_btn.pack(side="left")
        self.dot = tk.Label(action, text="●", bg=BG, fg=MUTED,
                            font=("Segoe UI", 11))
        self.dot.pack(side="left", padx=(px(16), px(5)))
        self.status = tk.Label(action, text="Stopped", bg=BG, fg=MUTED,
                               font=FONT_SEMI)
        self.status.pack(side="left")
        self.sel_lbl = ttk.Label(action, text="0 ticked", style="Sub.TLabel")
        self.sel_lbl.pack(side="right")
        self.hotkey_lbl = ttk.Label(action, text="", style="Sub.TLabel")
        self.hotkey_lbl.pack(side="right", padx=(px(0), px(16)))

        # ---- Body (fills the middle) ----
        body = ttk.Frame(root, style="TFrame")
        body.pack(side="top", fill="both", expand=True, padx=px(20), pady=(px(14), px(0)))

        head = ttk.Frame(body, style="TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="Terminals", style="Head.TLabel").pack(side="left")
        self.subs_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(head, text="Show sub-terminals", variable=self.subs_var,
                        style="Switch.TCheckbutton",
                        command=self.refresh).pack(side="left", padx=(px(16), px(0)))
        self.found_lbl = ttk.Label(head, text="", style="Sub.TLabel")
        self.found_lbl.pack(side="right")
        ttk.Label(head, text="Click a row to tick it  ·  Space  ·  Ctrl+A",
                  style="Sub.TLabel").pack(side="right", padx=(px(0), px(12)))

        card = tk.Frame(body, bg=LIST_BG, highlightbackground=BORDER,
                        highlightthickness=1, bd=0)
        card.pack(fill="both", expand=True, pady=(px(8), px(0)))
        self.check_off, self.check_on = self._make_checkboxes()
        self.tree = ttk.Treeview(
            card, style="Terminals.Treeview", height=9, selectmode="browse",
            columns=("shell", "folder", "detail"), show="tree headings",
        )
        self.tree.heading("#0", text="Terminal", anchor="w")
        self.tree.heading("shell", text="Shell", anchor="w")
        self.tree.heading("folder", text="Folder", anchor="w")
        self.tree.heading("detail", text="Title / running", anchor="w")
        self.tree.column("#0", width=px(160), minwidth=px(136), stretch=False)
        self.tree.column("shell", width=px(170), minwidth=px(120), stretch=False)
        self.tree.column("folder", width=px(216), minwidth=px(110), stretch=False)
        self.tree.column("detail", width=px(230), minwidth=px(120), stretch=True)
        self.tree.tag_configure("row", background=LIST_BG, foreground=FG)
        self.tree.tag_configure("row_on", background=SEL_BG, foreground=SEL_FG)
        self.tree.tag_configure("sub", background=LIST_BG, foreground=MUTED)
        self.tree.tag_configure("sub_on", background=SEL_BG, foreground=SEL_FG)
        self.tree.pack(side="left", fill="both", expand=True, padx=(px(6), px(0)), pady=px(6))
        # Ticking is explicit, so a stray click in empty space does nothing at
        # all. That is what the old Listbox got wrong: it toggled the nearest
        # row instead, which silently changed what was about to be fed.
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Return>", self._on_tree_space)
        self.tree.bind("<Control-a>", self._on_tree_ctrl_a)
        self.tree.bind("<Control-A>", self._on_tree_ctrl_a)
        sb = ttk.Scrollbar(card, style="Vertical.TScrollbar",
                           command=self.tree.yview)
        sb.pack(side="right", fill="y", padx=(px(0), px(3)), pady=px(6))
        self.tree.config(yscrollcommand=sb.set)

        # ---- Controls ----
        ctl = ttk.Frame(body, style="TFrame")
        ctl.pack(fill="x", pady=(px(14), px(0)))
        self.refresh_btn = ttk.Button(ctl, text="↻  Refresh",
                                      style="Ghost.TButton", command=self.refresh)
        self.refresh_btn.pack(side="left")
        self.kill_btn = ttk.Button(ctl, text="✕  Kill selected",
                                   style="GhostDanger.TButton",
                                   command=self.kill_selected)
        self.kill_btn.pack(side="left", padx=(px(8), px(0)))
        ttk.Label(ctl, text="Interval", style="Sub.TLabel").pack(side="left", padx=(px(18), px(8)))
        self.interval_var = tk.StringVar(value="3")
        ttk.Entry(ctl, textvariable=self.interval_var, width=5,
                  style="Dark.TEntry", justify="center").pack(side="left")
        ttk.Label(ctl, text="sec", style="Sub.TLabel").pack(side="left", padx=(px(8), px(0)))
        self.typing_guard_var = tk.BooleanVar(value=self.typing_guard_enabled)
        ttk.Checkbutton(
            ctl, text="Pause while I type",
            variable=self.typing_guard_var, style="Switch.TCheckbutton",
            command=self.toggle_typing_guard,
        ).pack(side="left", padx=(px(20), px(0)))
        ttk.Label(ctl, text="resume after", style="Sub.TLabel").pack(
            side="left", padx=(px(10), px(8)))
        self.typing_grace_var = tk.StringVar(
            value=f"{self.typing_grace_seconds:g}")
        grace_entry = ttk.Entry(ctl, textvariable=self.typing_grace_var, width=4,
                                style="Dark.TEntry", justify="center")
        grace_entry.pack(side="left")
        grace_entry.bind("<Return>", self.apply_typing_grace)
        grace_entry.bind("<FocusOut>", self.apply_typing_grace)
        ttk.Label(ctl, text="sec", style="Sub.TLabel").pack(side="left", padx=(px(8), px(0)))

        self.background_btn = ttk.Button(
            ctl, text="▾  Run in background", style="Ghost.TButton",
            command=self.run_in_background,
        )
        self.background_btn.pack(side="right")
        
        ctl2 = ttk.Frame(body, style="TFrame")
        ctl2.pack(fill="x", pady=(px(8), px(0)))
        self.topmost_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctl2, text="Always on top", variable=self.topmost_var,
                        style="Switch.TCheckbutton",
                        command=self.toggle_topmost).pack(side="right")
        self.startup_var = tk.BooleanVar(value=startup_is_enabled())
        ttk.Checkbutton(ctl2, text="Start with Windows",
                        variable=self.startup_var,
                        style="Switch.TCheckbutton",
                        command=self.toggle_startup).pack(
                            side="right", padx=(px(0), px(14))
                        )
        self.pet_var = tk.BooleanVar(value=self.pet_enabled)
        ttk.Checkbutton(ctl2, text="Show Pet", variable=self.pet_var,
                        style="Switch.TCheckbutton",
                        command=self.toggle_pet).pack(side="right", padx=(px(0), px(14)))
        self.pet_settings_btn = ttk.Button(ctl2, text="⚙ Pet Settings", style="Ghost.TButton", command=self.show_pet_settings)
        self.pet_settings_btn.pack(side="right", padx=(px(0), px(14)))

        self.toggle_topmost()
        self.refresh()
        self._init_hotkey()
        self._init_updates()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(10, self._dark_titlebar)
        # get the notification card on screen while we still hold focus, so no
        # later notification ever has to take it
        if start_hidden:
            root.after(20, self._start_hidden)
        else:
            root.after(20, self.toast.prepare)

    def _init_hotkey(self):
        """Claim the global Start/Stop hotkey, and say so either way."""
        self.hotkey = HotkeyListener(
            MOD_CONTROL | MOD_ALT, ord("S"), "Ctrl+Alt+S", self._on_hotkey
        )
        if self.hotkey.start():
            self.hotkey_lbl.config(text=f"{self.hotkey.label}  start all / stop")
            self.log_msg(f"Hotkey {self.hotkey.label} ready, works from any app.")
        else:
            self.hotkey_lbl.config(text=f"{self.hotkey.label}  unavailable")
            self.log_msg(
                f"⚠ Hotkey {self.hotkey.label} not registered "
                f"({self.hotkey.why_failed()}). Use the button instead."
            )

    # -- updates --------------------------------------------------------------
    def _init_updates(self):
        """Nothing happens at launch unless the user asked for the daily check."""
        if auto_check_due():
            self.root.after(UPDATE_CHECK_DELAY,
                            lambda: self.check_for_updates(manual=False))

    def toggle_auto_check(self):
        """Opt in or out of the once-a-day check. Either way, an update is only
        ever installed after the user presses Update now."""
        on = self.autocheck_var.get()
        setting_write(AUTO_CHECK_VALUE, 1 if on else 0)
        if on:
            self.log_msg("Update checks: automatic, once a day. Installing still asks.")
        else:
            self.log_msg("Update checks: only when you press Check for updates.")

    def check_for_updates(self, manual=False):
        """Ask GitHub, off the Tk thread. A manual check says something either
        way; an automatic one only speaks up when there is news."""
        if self.update_busy or self.update_dialog is not None:
            return
        self.update_busy = True
        if manual:
            self.update_btn.config(text="Checking...", state="disabled")
        threading.Thread(target=self._update_worker, args=(manual,),
                         daemon=True).start()

    def _update_worker(self, manual):
        try:
            release, error = fetch_latest_release(), None
        except Exception as exc:
            release, error = None, exc
        self.root.after(0, self._update_checked, manual, release, error)

    def _update_checked(self, manual, release, error):
        if self.closing:
            return
        self.update_busy = False
        self.update_btn.config(text="↑  Check for updates", state="normal")
        setting_write(LAST_CHECK_VALUE, str(int(time.time())))

        if error is not None:
            reason = describe_error(error)
            self.log_msg(f"⚠ Update check failed: {reason}.")
            if manual:
                messagebox.showwarning(
                    "Check for updates",
                    f"Could not reach GitHub: {reason}.\n\n"
                    "Check your connection and try again.",
                    parent=self.root,
                )
            return

        version = release["version"]
        if not version or not is_newer(version, APP_VERSION):
            self.log_msg(f"No update: v{APP_VERSION} is the latest release.")
            if manual:
                self.toast.show("Up to date",
                                f"v{APP_VERSION} is the latest release.",
                                accent=BLUE)
            return

        # A skipped version stays skipped until the user asks, or a later one
        # ships. Pressing the button is asking, so it overrides the skip.
        if not manual and setting_read(SKIPPED_VERSION_VALUE) == version:
            self.log_msg(f"Update v{version} is available (skipped).")
            return

        self.log_msg(f"Update available: v{version}.")
        self.update_dialog = UpdateDialog(self, release)

    def install_update(self, release, installer_path):
        """Hand over to the downloaded installer and get out of its way: it
        cannot replace this exe while the exe is still running."""
        hidden = self.root.state() == "withdrawn"
        try:
            run_installer(installer_path, relaunch_hidden=hidden)
        except OSError as error:
            self.update_dialog = None
            self.log_msg(f"⚠ Could not start the installer: {error}.")
            messagebox.showerror(
                "Update",
                f"The installer could not be started ({error}).\n\n"
                f"You can install it by hand from:\n{installer_path}",
                parent=self.root,
            )
            return
        setting_write(SKIPPED_VERSION_VALUE, "")
        self.log_msg(f"Installing v{release['version']}, the app will restart.")
        self.on_close()

    def _on_hotkey(self):
        """Called on the listener thread, so bounce into the Tk thread."""
        self.root.after(0, self._hotkey_toggle)

    def _hotkey_toggle(self):
        """
        The hotkey is meant to work without coming back to the window, so
        starting picks every real terminal itself rather than relying on what
        happens to be selected. Sub-terminals are never included.
        """
        if self.running:
            self.stop()
            self.log_msg(f"{self.hotkey.label} pressed, stopped.")
            self.toast.show("Paused", "No terminals are being fed.", accent=RED)
            return
        n = self.tick_all_main()
        if not n:
            self.log_msg(f"{self.hotkey.label} pressed, but no terminals found.")
            self.toast.show("Nothing to feed", "No terminals are open right now.",
                            accent=BLUE)
            return
        self.log_msg(f"{self.hotkey.label} pressed, picked all {n} terminal(s).")
        self.start()
        if self.running:
            plural = "s" if n != 1 else ""
            self.toast.show(
                "Auto-Enter running",
                f"{n} terminal{plural} · Enter every {self.interval_used:g}s",
                accent=GREEN,
            )

    def tick_all_main(self):
        """Rescan, then tick every real terminal and no sub-terminal.
        Returns how many are ticked."""
        self.refresh()
        self.checked = {t["pid"] for t in self.targets if not t["nested"]}
        for iid in self.by_pid:
            self._restyle(str(iid))
        self._on_select()
        return len(self.checked)

    def _make_checkboxes(self, size=None):
        """
        Draw the tick boxes at runtime, so there is no image file to ship and
        the colours always match the theme. Unset pixels stay transparent, which
        lets the row background show through.
        """
        size = size or px(15)
        off = tk.PhotoImage(width=size, height=size)
        on = tk.PhotoImage(width=size, height=size)
        last = size - 1
        for x in range(size):
            for y in range(size):
                if (x in (0, last)) and (y in (0, last)):
                    continue                      # clipped corners read rounded
                edge = x in (0, last) or y in (0, last)
                off.put(BORDER if edge else LIST_BG, (x, y))
                on.put(GREEN_D if edge else GREEN, (x, y))
        # tick, drawn in fractions of the box so it scales with the display
        stroke = max(2, size // 7)
        pts = [(0.22, 0.50), (0.30, 0.60), (0.40, 0.71),
               (0.52, 0.56), (0.64, 0.41), (0.76, 0.26)]
        for fx, fy in pts:
            bx, by = int(fx * size), int(fy * size)
            for dx in range(max(1, stroke - 1)):
                for dy in range(stroke):
                    on.put("#08130D", (min(bx + dx, last), max(by - dy, 0)))
        return off, on

    def _row_tag(self, t, on):
        if t["nested"]:
            return "sub_on" if on else "sub"
        return "row_on" if on else "row"

    def _insert_row(self, t, parent=""):
        iid = str(t["pid"])
        if t["nested"]:
            shell = f"sub {t['shell']}"
            if t["owner"]:
                shell += f"  via {t['owner']}"
        else:
            shell = f"{'WT' if t['kind'] == 'wt' else 'Console'}  {t['shell']}"
        detail = f"'{t['title'][:40]}'" if t["title"] else ""
        if t["prog"]:
            detail = f"{detail}  [{t['prog']}]".strip()
        on = t["pid"] in self.checked
        self.tree.insert(
            parent, "end", iid=iid, open=True, text=f"  pid {t['pid']}",
            image=self.check_on if on else self.check_off,
            values=(shell, t["cwd"] or "-", detail or "-"),
            tags=(self._row_tag(t, on),),
        )

    def _restyle(self, iid):
        t = self.by_pid[int(iid)]
        on = t["pid"] in self.checked
        self.tree.item(iid, image=self.check_on if on else self.check_off,
                       tags=(self._row_tag(t, on),))

    def _set_checked(self, iid, on):
        pid = int(iid)
        if on:
            self.checked.add(pid)
        else:
            self.checked.discard(pid)
        self._restyle(iid)
        self._on_select()

    def _on_tree_click(self, event):
        """Toggle the row under the pointer, and only ever that row."""
        region = self.tree.identify_region(event.x, event.y)
        if region in ("heading", "separator"):
            return None                      # let Tk resize / press the heading
        iid = self.tree.identify_row(event.y)
        if not iid:
            return "break"                   # empty space: do nothing
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._set_checked(iid, int(iid) not in self.checked)
        return "break"                       # no drag-select, no range toggle

    def _on_tree_space(self, _event=None):
        iid = self.tree.focus()
        if iid:
            self._set_checked(iid, int(iid) not in self.checked)
        return "break"

    def _on_tree_ctrl_a(self, _event=None):
        n = self.tick_all_main()
        self.log_msg(f"Ticked all {n} terminal(s)." if n
                     else "No terminals to tick.")
        return "break"

    def selected_targets(self):
        """The rows the user ticked, in the order they are listed."""
        return [t for t in self.targets if t["pid"] in self.checked]

    def _dark_titlebar(self):
        """Paint the native title bar dark to match the app (Win10 20H1+/Win11)."""
        try:
            was_visible = self.root.state() != "withdrawn"
            dark_titlebar(self.root)
            # force the frame to repaint with the new attribute
            self.root.withdraw()
            if was_visible:
                self.root.deiconify()
                self.toggle_topmost()
        except Exception:
            pass

    def _build_style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", background=BG, foreground=FG, font=FONT_UI)
        style.configure("TFrame", background=BG)
        style.configure("TLabel", background=BG, foreground=FG, font=FONT_UI)
        style.configure("Title.TLabel", foreground=FG, font=FONT_TITLE)
        style.configure("Sub.TLabel", foreground=MUTED, font=FONT_SUB)
        style.configure("Head.TLabel", foreground=FG, font=FONT_SEMI)

        style.configure("Accent.TButton", background=GREEN, foreground="#08130D",
                        font=FONT_SEMI, padding=(px(22), px(10)), borderwidth=0,
                        relief="flat", focuscolor=GREEN)
        style.map("Accent.TButton",
                  background=[("active", GREEN_D), ("pressed", GREEN_D)],
                  foreground=[("disabled", "#5a6b62")])

        style.configure("Danger.TButton", background=RED, foreground="#FFFFFF",
                        font=FONT_SEMI, padding=(px(22), px(10)), borderwidth=0,
                        relief="flat", focuscolor=RED)
        style.map("Danger.TButton",
                  background=[("active", RED_D), ("pressed", RED_D)])

        style.configure("Ghost.TButton", background=PANEL, foreground=FG,
                        font=FONT_UI, padding=(px(14), px(8)), borderwidth=1,
                        relief="flat", focuscolor=PANEL, bordercolor=BORDER)
        style.map("Ghost.TButton",
                  background=[("active", HOVER)],
                  bordercolor=[("active", MUTED)])

        # Same weight as Ghost, red lettering: destructive but not the main action.
        style.configure("GhostDanger.TButton", background=PANEL, foreground=RED,
                        font=FONT_UI, padding=(px(14), px(8)), borderwidth=1,
                        relief="flat", focuscolor=PANEL, bordercolor=BORDER)
        style.map("GhostDanger.TButton",
                  background=[("active", HOVER)],
                  foreground=[("active", RED_D)],
                  bordercolor=[("active", RED)])

        style.configure("Dark.TEntry", fieldbackground=PANEL, foreground=FG,
                        insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, borderwidth=1, padding=px(6))
        style.map("Dark.TEntry", bordercolor=[("focus", GREEN)],
                  lightcolor=[("focus", GREEN)], darkcolor=[("focus", GREEN)])

        style.configure("Switch.TCheckbutton", background=BG, foreground=MUTED,
                        focuscolor=BG, font=FONT_SUB)
        style.map("Switch.TCheckbutton",
                  background=[("active", BG)], foreground=[("active", FG)],
                  indicatorcolor=[("selected", GREEN), ("!selected", BORDER)])

        # Terminal list. Row colours come from tags, so the built-in selection
        # highlight is deliberately faint: the tick box is what marks a target,
        # and a focus ring that looked like a selection would be misleading.
        style.configure("Terminals.Treeview", background=LIST_BG,
                        fieldbackground=LIST_BG, foreground=FG, font=FONT_MONO,
                        rowheight=px(25), borderwidth=0, relief="flat")
        style.map("Terminals.Treeview",
                  background=[("selected", HOVER)],
                  foreground=[("selected", FG)])
        style.configure("Terminals.Treeview.Heading", background=PANEL,
                        foreground=MUTED, font=FONT_SUB, relief="flat",
                        borderwidth=0, padding=(px(8), px(7)))
        style.map("Terminals.Treeview.Heading",
                  background=[("active", HOVER)], foreground=[("active", FG)])
        style.layout("Terminals.Treeview", [
            ("Treeview.treearea", {"sticky": "nswe"}),   # drop the focus border
        ])
        # No expand/collapse arrow: every group is always open, so an arrow would
        # be a control that looks clickable but has nothing to do. Depth is still
        # shown by indentation, and this keeps every row clicking the same way.
        style.layout("Terminals.Treeview.Item", [
            ("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}),
                ("Treeitem.text", {"side": "left", "sticky": ""}),
            ]}),
        ])

        # Download progress in the update dialog: a flat green line, no relief,
        # so it reads as the same accent as the Start button.
        style.configure("Update.Horizontal.TProgressbar", troughcolor=PANEL,
                        background=GREEN, bordercolor=BORDER, lightcolor=GREEN,
                        darkcolor=GREEN, borderwidth=1, thickness=px(6))

        style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTED, relief="flat",
                        arrowsize=px(13))
        style.map("Vertical.TScrollbar", background=[("active", MUTED)])

    def set_status(self, running, n=0):
        self.pet.set_status(running)
        if hasattr(self, 'pet_settings_dialog') and self.pet_settings_dialog and self.pet_settings_dialog.win.winfo_exists():
            self.pet_settings_dialog._update_preview()
            
        if running:
            plural = "s" if n != 1 else ""
            self.dot.config(fg=GREEN)
            self.status.config(text=f"Running · {n} terminal{plural}", fg=GREEN)
        else:
            self.dot.config(fg=MUTED)
            self.status.config(text="Stopped", fg=MUTED)

    def _show_typing_pause(self, paused):
        """Swap the status line for the duration of a typing hold. Called on
        the Tk thread, and only on a change, so it never fights set_status."""
        if paused == self.typing_pause_shown:
            return
        self.typing_pause_shown = paused
        if not self.running:
            return
        if paused:
            self.dot.config(fg=BLUE)
            self.status.config(text="Holding Enter while you type", fg=BLUE)
            self.log_msg("You are typing, holding Enter.")
        else:
            self.log_msg("Typing stopped, feeding again.")
            self.set_status(True, len(self.active))

    def _on_select(self, _event=None):
        self.sel_lbl.config(text=f"{len(self.checked)} ticked")

    def toggle_topmost(self):
        self.root.attributes("-topmost", self.topmost_var.get())

    def toggle_startup(self):
        enabled = self.startup_var.get()
        try:
            set_startup_enabled(enabled)
        except OSError as error:
            self.startup_var.set(not enabled)
            self.log_msg(f"Could not change Windows startup: {error}")
            messagebox.showerror(
                "Windows startup",
                f"Windows could not update the startup setting.\n\n{error}",
                parent=self.root,
            )
            return
        state = "enabled" if enabled else "disabled"
        self.log_msg(f"Start with Windows {state}.")

    def toggle_pet(self):
        on = self.pet_var.get()
        setting_write(SHOW_PET_VALUE, 1 if on else 0)
        self.pet.toggle_visibility(on)
        self.log_msg("Status pet " + ("shown" if on else "hidden") + ".")

    def toggle_typing_guard(self):
        on = self.typing_guard_var.get()
        setting_write(PAUSE_WHILE_TYPING_VALUE, 1 if on else 0)
        self.typing_guard_enabled = on
        if not on:
            self._show_typing_pause(False)
        self.log_msg(
            "Pausing while you type " + ("enabled." if on else "disabled.")
        )

    def apply_typing_grace(self, _event=None):
        """Take the grace typed in the box: clamp it, save it, and let the
        running worker pick it up on its next tick. Bad input puts the box
        back to the value in force."""
        try:
            typed = float(self.typing_grace_var.get().replace(",", "."))
        except ValueError:
            self.log_msg("Typing pause must be a number of seconds.")
            self.typing_grace_var.set(f"{self.typing_grace_seconds:g}")
            return
        grace = clamp_typing_grace(typed)
        self.typing_grace_var.set(f"{grace:g}")
        if grace == self.typing_grace_seconds:
            return
        self.typing_grace_seconds = grace
        setting_write(TYPING_GRACE_VALUE, f"{grace:g}")
        self.log_msg(f"Enter now resumes {grace:g}s after you stop typing.")

    def show_pet_settings(self):
        if not hasattr(self, 'pet_settings_dialog') or not self.pet_settings_dialog or not self.pet_settings_dialog.win.winfo_exists():
            self.pet_settings_dialog = PetSettingsDialog(self)
        else:
            self.pet_settings_dialog.win.lift()

    def run_in_background(self):
        if self.closing:
            return
        was_visible = self.root.state() != "withdrawn"
        if not self.tray.start():
            reason = self.tray.why_failed()
            if not was_visible:
                self.restore_window()
            self.log_msg(f"Could not run in background: {reason}.")
            messagebox.showerror(
                "Run in background",
                f"The notification-area icon could not be created ({reason}).\n\n"
                "The app will stay visible so you can still control it.",
                parent=self.root,
            )
            return
        self.log_msg("Running in background. Click the tray icon to reopen.")
        self.root.withdraw()
        if was_visible:
            self.toast.show(
                "Running in background",
                "Click the tray icon to reopen the app.",
                accent=BLUE,
            )

    def _start_hidden(self):
        """
        Take the sign-in launch straight to the notification area.

        This is not run_in_background: at sign-in there is no window to hide and
        nobody to answer a dialog, and the taskbar may need a few more seconds
        before it will take an icon at all. So it retries quietly, and only
        shows the window if the icon never happens, which at least leaves the
        user something to click instead of an invisible process.
        """
        self._claim_tray(1)

    def _claim_tray(self, attempt):
        if self.closing:
            return
        if self.tray.start():
            self.log_msg("Running in background. Click the tray icon to reopen.")
            return
        if attempt < BACKGROUND_TRAY_ATTEMPTS:
            self.root.after(
                BACKGROUND_TRAY_RETRY_MS, lambda: self._claim_tray(attempt + 1)
            )
            return
        self.log_msg(
            f"Could not run in background: {self.tray.why_failed()}. "
            "Showing the window instead."
        )
        self.restore_window()

    def on_second_launch(self):
        """
        Someone started the app while this copy was already running.

        That copy has already quit, so all that is left is to make this one
        visible: from the user's side, launching the app they cannot see simply
        brings it back.
        """
        if self.closing:
            return
        self.restore_window()
        self.log_msg("Already running, so this window came back instead of a second copy.")

    def _on_tray_open(self):
        if not self.closing:
            self.root.after(0, self.restore_window)

    def _on_tray_exit(self):
        if not self.closing:
            self.root.after(0, self.on_close)

    def restore_window(self):
        if self.closing:
            return
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.toggle_topmost()
        user32.SetForegroundWindow(frame_hwnd(self.root))
        self.toast.prepare()

    def log_msg(self, msg):
        self.log.config(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def refresh(self):
        self.all_targets = find_targets()
        show_subs = self.subs_var.get()
        self.targets = [t for t in self.all_targets
                        if show_subs or not t["nested"]]
        self.by_pid = {t["pid"]: t for t in self.targets}
        # ticks survive a rescan, but only for terminals that still exist
        self.checked &= set(self.by_pid)
        self.tree.delete(*self.tree.get_children())
        for t in self.targets:                     # real terminals first, so a
            if not t["nested"]:                    # sub-shell can hang off one
                self._insert_row(t)
        for t in self.targets:
            if t["nested"]:
                parent = str(t["root_pid"])
                self._insert_row(t, parent if self.tree.exists(parent) else "")
        subs = sum(1 for t in self.all_targets if t["nested"])
        real = len(self.all_targets) - subs
        if subs and not show_subs:
            self.found_lbl.config(text=f"{real} found · {subs} sub hidden")
        elif subs:
            self.found_lbl.config(text=f"{real} found · {subs} sub")
        else:
            self.found_lbl.config(text=f"{real} found")
        self._on_select()
        wt = sum(1 for t in self.all_targets
                 if t["kind"] == "wt" and not t["nested"])
        cc = real - wt
        extra = f", {subs} sub-terminal(s) skipped" if subs and not show_subs else ""
        self.log_msg(
            f"Found {real} terminal(s): {wt} WT tab(s), {cc} classic{extra}."
        )

    def kill_selected(self):
        """Close the selected terminals: terminate each shell and everything
        running inside it. Destructive, so it asks first."""
        chosen = self.selected_targets()
        if not chosen:
            self.log_msg("Nothing ticked. Tick the terminals to close first.")
            return
        plural = "s" if len(chosen) != 1 else ""
        listing = "\n".join(f"  pid {t['pid']}   {t['label'][:55]}" for t in chosen)
        if not messagebox.askyesno(
            f"Close {len(chosen)} terminal{plural}?",
            f"This kills each shell and everything running inside it. "
            f"Unsaved work in those terminals is lost.\n\n{listing}",
            icon="warning", default="no", parent=self.root,
        ):
            return

        killed_pids = set()
        for t in chosen:
            n = kill_process_tree(t["pid"])
            if n:
                killed_pids.add(t["pid"])
                extra = f" (+{n - 1} child process(es))" if n > 1 else ""
                self.log_msg(f"Closed pid {t['pid']}  {t['label'][:40]}{extra}")
            else:
                self.log_msg(f"⚠ Could not close pid {t['pid']}, already gone or access denied.")

        if self.running and killed_pids:
            self.active = [x for x in self.active if x[0] not in killed_pids]
            if self.active:
                self.set_status(True, len(self.active))
            else:
                self.log_msg("No terminals left to feed.")
                self.stop()
        self.refresh()

    def toggle(self):
        if self.running:
            self.stop()
        else:
            self.start()

    def start(self):
        # a value typed but not yet confirmed with Enter/Tab still counts
        self.apply_typing_grace()
        chosen = self.selected_targets()
        if not chosen:
            self.log_msg("Nothing ticked. Tick at least one terminal.")
            return
        try:
            interval = max(0.3, float(self.interval_var.get()))
        except ValueError:
            self.log_msg("Interval must be a number.")
            return
        targets = [(t["pid"], t["label"][:40], t["kind"]) for t in chosen]
        self.active = targets
        self.interval_used = interval
        self.typing_pause_shown = False
        self.stop_evt.clear()
        self.running = True
        self.start_btn.config(text="■  Stop", style="Danger.TButton")
        self.set_status(True, len(targets))
        self.log_msg(f"Started. Enter every {interval:g}s to {len(targets)} terminal(s).")
        self.worker = threading.Thread(
            target=self._loop, args=(interval,), daemon=True
        )
        self.worker.start()

    def stop(self):
        self.stop_evt.set()
        self.running = False
        self.start_btn.config(text="▶  Start", style="Accent.TButton")
        self.set_status(False)
        self.log_msg("Stopped.")

    def _held_by_typing(self):
        """
        pids whose Enter must wait because the user is typing in them. Only the
        focused terminal is held; when focus is a Windows Terminal window its
        tabs cannot be told apart, so every WT tab waits and every classic
        console carries on.
        """
        if not self.typing_guard_enabled:
            return set()
        fg_hwnd, fg_kind = foreground_terminal()
        if not fg_kind or idle_milliseconds() >= self.typing_grace_seconds * 1000:
            return set()
        active = list(self.active)
        if fg_kind == "wt":
            return {pid for pid, _label, kind in active if kind == "wt"}
        return {
            pid for pid, _label, kind in active
            if kind == "classic" and console_window_of(pid) == fg_hwnd
        }

    def _loop(self, interval):
        while not self.stop_evt.is_set():
            # copy: kill_selected() can drop entries from self.active mid-run
            held = self._held_by_typing()
            for pid, title, _kind in list(self.active):
                if pid in held:
                    continue
                ok = send_enter_to_pid(pid)
                if not ok:
                    self.root.after(
                        0, self.log_msg,
                        f"⚠ pid {pid} ({title}) not reachable, tab closed? Refresh.",
                    )
            self.root.after(0, self._show_typing_pause, bool(held))
            self.stop_evt.wait(interval)

    def on_close(self):
        if self.closing:
            return
        self.closing = True
        self.stop_evt.set()
        if self.instance is not None:
            self.instance.release()
        self.hotkey.stop()
        self.tray.stop()
        self.toast.destroy()
        self.pet.destroy()
        self.root.destroy()


if __name__ == "__main__":
    background = BACKGROUND_ARGUMENT in sys.argv[1:]
    instance = SingleInstance()
    if not instance.claim():
        # A copy is already running. Ring its doorbell so it shows itself and
        # leave, unless this is the silent sign-in launch, which has nothing to
        # ask for: the copy already running IS the startup copy.
        if not background and not instance.ring():
            # The other copy is not answering (still starting, or wedged). Say
            # so, otherwise launching the app looks like it did nothing at all.
            warning = tk.Tk()
            warning.withdraw()
            messagebox.showinfo(
                "Terminal Auto-Enter",
                "Terminal Auto-Enter is already running.\n\n"
                "Look for its icon in the notification area, next to the clock.",
            )
            warning.destroy()
        sys.exit(0)

    root = tk.Tk()
    app = App(root, start_hidden=background, instance=instance)
    instance.listen(root, app.on_second_launch)
    root.mainloop()
