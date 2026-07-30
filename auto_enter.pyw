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
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk


def resource_path(*parts):
    """Locate a bundled resource whether running from source or a PyInstaller
    onefile build (which unpacks data into sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)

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


class App:
    def __init__(self, root):
        self.root = root
        self.running = False
        self.worker = None
        self.stop_evt = threading.Event()
        self.all_targets = []  # everything found, tabs and sub-shells
        self.targets = []      # the filtered rows currently in the tree
        self.by_pid = {}       # pid -> target, for the rows in the tree
        self.checked = set()   # pids ticked for feeding, the real selection
        self.active = []       # (pid, label) currently being fed by the worker
        self.interval_used = 0.0

        global SCALE
        SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)

        # after SCALE, because the card sizes itself from it
        self.toast = Toast(root)

        root.title("Terminal Auto-Enter")
        # Fit the work area: at 125% the old fixed 884 was taller than the
        # screen, which pushed the Activity log off the bottom edge.
        wl, wt, wr, wb = work_area()
        width = min(px(910), wr - wl - px(24))
        height = min(px(884), wb - wt - px(24))
        root.geometry(f"{width}x{height}")
        root.minsize(min(px(754), width), min(px(700), height))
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
        self.topmost_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctl, text="Always on top", variable=self.topmost_var,
                        style="Switch.TCheckbutton",
                        command=self.toggle_topmost).pack(side="right")

        self.toggle_topmost()
        self.refresh()
        self._init_hotkey()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(10, self._dark_titlebar)
        # get the notification card on screen while we still hold focus, so no
        # later notification ever has to take it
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
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            if not hwnd:
                hwnd = self.root.winfo_id()
            dwm = ctypes.WinDLL("dwmapi")
            value = ctypes.c_int(1)
            # 20 = DWMWA_USE_IMMERSIVE_DARK_MODE (Win10 20H1+/Win11); 19 = older.
            for attr in (20, 19):
                hr = dwm.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)
                )
                if hr == 0:
                    break
            # force the frame to repaint with the new attribute
            self.root.withdraw()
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

        style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTED, relief="flat",
                        arrowsize=px(13))
        style.map("Vertical.TScrollbar", background=[("active", MUTED)])

    def set_status(self, running, n=0):
        if running:
            plural = "s" if n != 1 else ""
            self.dot.config(fg=GREEN)
            self.status.config(text=f"Running · {n} terminal{plural}", fg=GREEN)
        else:
            self.dot.config(fg=MUTED)
            self.status.config(text="Stopped", fg=MUTED)

    def _on_select(self, _event=None):
        self.sel_lbl.config(text=f"{len(self.checked)} ticked")

    def toggle_topmost(self):
        self.root.attributes("-topmost", self.topmost_var.get())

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
        chosen = self.selected_targets()
        if not chosen:
            self.log_msg("Nothing ticked. Tick at least one terminal.")
            return
        try:
            interval = max(0.3, float(self.interval_var.get()))
        except ValueError:
            self.log_msg("Interval must be a number.")
            return
        targets = [(t["pid"], t["label"][:40]) for t in chosen]
        self.active = targets
        self.interval_used = interval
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

    def _loop(self, interval):
        while not self.stop_evt.is_set():
            # copy: kill_selected() can drop entries from self.active mid-run
            for pid, title in list(self.active):
                ok = send_enter_to_pid(pid)
                if not ok:
                    self.root.after(
                        0, self.log_msg,
                        f"⚠ pid {pid} ({title}) not reachable, tab closed? Refresh.",
                    )
            self.stop_evt.wait(interval)

    def on_close(self):
        self.stop_evt.set()
        self.hotkey.stop()
        self.toast.destroy()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
