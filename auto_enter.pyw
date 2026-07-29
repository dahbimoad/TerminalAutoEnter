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
        fg_pid = deepest_child(pid)
        fg_name = procs.get(fg_pid, ("", 0))[0]
        fg = fg_name[:-4] if fg_name.endswith(".exe") else fg_name
        cwd = short_cwd(get_process_cwd(fg_pid))
        shell = name[:-4]
        if nested:
            via = owner[:-4] if owner.endswith(".exe") else owner
            parts = [f"└ sub {shell}"]
            if via:
                parts.append(f"via {via}")
        else:
            parts = [f"WT {shell}"]
        if cwd:
            parts.append(cwd)
        if title and title.lower() not in ("windows powershell", "command prompt"):
            parts.append(f"'{title[:35]}'")
        if fg and fg_pid != pid:
            parts.append(f"[{fg}]")
        targets.append({
            "pid": pid, "label": "  ".join(parts), "kind": "wt",
            "nested": nested, "root_pid": root_pid,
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
        parts = ["Console"]
        if cwd:
            parts.append(cwd)
        parts.append(f"'{c['title'][:35]}'")
        targets.append({
            "pid": c["client_pid"], "label": "  ".join(parts), "kind": "classic",
            "nested": False, "root_pid": c["client_pid"],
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


class App:
    def __init__(self, root):
        self.root = root
        self.running = False
        self.worker = None
        self.stop_evt = threading.Event()
        self.all_targets = []  # everything found, tabs and sub-shells
        self.targets = []      # parallel to listbox rows (filtered view)
        self.active = []       # (pid, label) currently being fed by the worker

        root.title("Terminal Auto-Enter")
        root.geometry("910x884")
        root.minsize(754, 780)
        root.configure(bg=BG)
        try:
            root.iconbitmap(resource_path("assets", "icon.ico"))
        except Exception:
            pass
        self._build_style()

        # ---- Header ----
        header = ttk.Frame(root, style="TFrame")
        header.pack(fill="x", padx=20, pady=(18, 12))
        self.logo_img = None
        try:
            self.logo_img = tk.PhotoImage(file=resource_path("assets", "icon_40.png"))
            ttk.Label(header, image=self.logo_img, style="TLabel").pack(side="left")
        except Exception:
            pass
        titlebox = ttk.Frame(header, style="TFrame")
        titlebox.pack(side="left", padx=(14, 0))
        ttk.Label(titlebox, text="Terminal Auto-Enter",
                  style="Title.TLabel").pack(anchor="w")
        ttk.Label(titlebox,
                  text="Auto-press Enter in your terminals, zero interruption",
                  style="Sub.TLabel").pack(anchor="w", pady=(1, 0))

        tk.Frame(root, bg=BORDER, height=1).pack(fill="x")

        # ---- Activity (packed bottom-up so it never gets clipped) ----
        act = ttk.Frame(root, style="TFrame")
        act.pack(side="bottom", fill="x", padx=20, pady=(0, 16))
        ttk.Label(act, text="Activity", style="Head.TLabel").pack(anchor="w",
                                                                  pady=(0, 6))
        logframe = tk.Frame(act, bg=PANEL, highlightbackground=BORDER,
                            highlightthickness=1, bd=0)
        logframe.pack(fill="both", expand=True)
        self.log = tk.Text(logframe, height=5, state="disabled", wrap="word",
                           bg=PANEL, fg=MUTED, font=FONT_MONO, bd=0,
                           highlightthickness=0, relief="flat", padx=10, pady=8)
        self.log.pack(fill="both", expand=True)

        # ---- Action bar ----
        action = ttk.Frame(root, style="TFrame")
        action.pack(side="bottom", fill="x", padx=20, pady=(16, 10))
        self.start_btn = ttk.Button(action, text="▶  Start",
                                    style="Accent.TButton", command=self.toggle)
        self.start_btn.pack(side="left")
        self.dot = tk.Label(action, text="●", bg=BG, fg=MUTED,
                            font=("Segoe UI", 11))
        self.dot.pack(side="left", padx=(16, 5))
        self.status = tk.Label(action, text="Stopped", bg=BG, fg=MUTED,
                               font=FONT_SEMI)
        self.status.pack(side="left")
        self.sel_lbl = ttk.Label(action, text="0 selected", style="Sub.TLabel")
        self.sel_lbl.pack(side="right")
        self.hotkey_lbl = ttk.Label(action, text="", style="Sub.TLabel")
        self.hotkey_lbl.pack(side="right", padx=(0, 16))

        # ---- Body (fills the middle) ----
        body = ttk.Frame(root, style="TFrame")
        body.pack(side="top", fill="both", expand=True, padx=20, pady=(14, 0))

        head = ttk.Frame(body, style="TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="Terminals", style="Head.TLabel").pack(side="left")
        self.subs_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(head, text="Show sub-terminals", variable=self.subs_var,
                        style="Switch.TCheckbutton",
                        command=self.refresh).pack(side="left", padx=(16, 0))
        self.found_lbl = ttk.Label(head, text="", style="Sub.TLabel")
        self.found_lbl.pack(side="right")
        ttk.Label(head, text="Ctrl / Shift-click to pick several",
                  style="Sub.TLabel").pack(side="right", padx=(0, 12))

        card = tk.Frame(body, bg=LIST_BG, highlightbackground=BORDER,
                        highlightthickness=1, bd=0)
        card.pack(fill="both", expand=True, pady=(8, 0))
        self.listbox = tk.Listbox(
            card, selectmode=tk.MULTIPLE, activestyle="none", height=8,
            bg=LIST_BG, fg=FG, font=FONT_MONO, bd=0, highlightthickness=0,
            relief="flat", selectbackground=SEL_BG, selectforeground=SEL_FG,
        )
        self.listbox.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=6)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)
        sb = ttk.Scrollbar(card, style="Vertical.TScrollbar",
                           command=self.listbox.yview)
        sb.pack(side="right", fill="y", padx=(0, 3), pady=6)
        self.listbox.config(yscrollcommand=sb.set)

        # ---- Controls ----
        ctl = ttk.Frame(body, style="TFrame")
        ctl.pack(fill="x", pady=(14, 0))
        self.refresh_btn = ttk.Button(ctl, text="↻  Refresh",
                                      style="Ghost.TButton", command=self.refresh)
        self.refresh_btn.pack(side="left")
        self.kill_btn = ttk.Button(ctl, text="✕  Kill selected",
                                   style="GhostDanger.TButton",
                                   command=self.kill_selected)
        self.kill_btn.pack(side="left", padx=(8, 0))
        ttk.Label(ctl, text="Interval", style="Sub.TLabel").pack(side="left", padx=(18, 8))
        self.interval_var = tk.StringVar(value="3")
        ttk.Entry(ctl, textvariable=self.interval_var, width=5,
                  style="Dark.TEntry", justify="center").pack(side="left")
        ttk.Label(ctl, text="sec", style="Sub.TLabel").pack(side="left", padx=(8, 0))
        self.topmost_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ctl, text="Always on top", variable=self.topmost_var,
                        style="Switch.TCheckbutton",
                        command=self.toggle_topmost).pack(side="right")

        self.toggle_topmost()
        self.refresh()
        self._init_hotkey()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(10, self._dark_titlebar)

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
            return
        n = self.select_all_main()
        if not n:
            self.log_msg(f"{self.hotkey.label} pressed, but no terminals found.")
            return
        self.log_msg(f"{self.hotkey.label} pressed, picked all {n} terminal(s).")
        self.start()

    def select_all_main(self):
        """Rescan, then select every real terminal and no sub-terminal.
        Returns how many are selected."""
        self.refresh()
        self.listbox.selection_clear(0, "end")
        for i, t in enumerate(self.targets):
            if not t["nested"]:
                self.listbox.selection_set(i)
        self._on_select()
        return len(self.listbox.curselection())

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
                        font=FONT_SEMI, padding=(22, 10), borderwidth=0,
                        relief="flat", focuscolor=GREEN)
        style.map("Accent.TButton",
                  background=[("active", GREEN_D), ("pressed", GREEN_D)],
                  foreground=[("disabled", "#5a6b62")])

        style.configure("Danger.TButton", background=RED, foreground="#FFFFFF",
                        font=FONT_SEMI, padding=(22, 10), borderwidth=0,
                        relief="flat", focuscolor=RED)
        style.map("Danger.TButton",
                  background=[("active", RED_D), ("pressed", RED_D)])

        style.configure("Ghost.TButton", background=PANEL, foreground=FG,
                        font=FONT_UI, padding=(14, 8), borderwidth=1,
                        relief="flat", focuscolor=PANEL, bordercolor=BORDER)
        style.map("Ghost.TButton",
                  background=[("active", HOVER)],
                  bordercolor=[("active", MUTED)])

        # Same weight as Ghost, red lettering: destructive but not the main action.
        style.configure("GhostDanger.TButton", background=PANEL, foreground=RED,
                        font=FONT_UI, padding=(14, 8), borderwidth=1,
                        relief="flat", focuscolor=PANEL, bordercolor=BORDER)
        style.map("GhostDanger.TButton",
                  background=[("active", HOVER)],
                  foreground=[("active", RED_D)],
                  bordercolor=[("active", RED)])

        style.configure("Dark.TEntry", fieldbackground=PANEL, foreground=FG,
                        insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER, borderwidth=1, padding=6)
        style.map("Dark.TEntry", bordercolor=[("focus", GREEN)],
                  lightcolor=[("focus", GREEN)], darkcolor=[("focus", GREEN)])

        style.configure("Switch.TCheckbutton", background=BG, foreground=MUTED,
                        focuscolor=BG, font=FONT_SUB)
        style.map("Switch.TCheckbutton",
                  background=[("active", BG)], foreground=[("active", FG)],
                  indicatorcolor=[("selected", GREEN), ("!selected", BORDER)])

        style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=BG,
                        bordercolor=BG, arrowcolor=MUTED, relief="flat",
                        arrowsize=13)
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
        n = len(self.listbox.curselection())
        self.sel_lbl.config(text=f"{n} selected")

    def toggle_topmost(self):
        self.root.attributes("-topmost", self.topmost_var.get())

    def log_msg(self, msg):
        self.log.config(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def refresh(self):
        prev = {self.targets[i]["pid"] for i in self.listbox.curselection()}
        self.all_targets = find_targets()
        show_subs = self.subs_var.get()
        self.targets = [t for t in self.all_targets
                        if show_subs or not t["nested"]]
        self.listbox.delete(0, "end")
        for i, t in enumerate(self.targets):
            self.listbox.insert("end", f"pid {t['pid']:<7} {t['label']}")
            if t["nested"]:
                # dimmed so sub-shells never read as one of your terminals
                self.listbox.itemconfig(i, foreground=MUTED)
        # re-select previously selected pids if still present
        for i, t in enumerate(self.targets):
            if t["pid"] in prev:
                self.listbox.selection_set(i)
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
        sel = self.listbox.curselection()
        if not sel:
            self.log_msg("Nothing selected. Pick the terminals to close first.")
            return
        chosen = [self.targets[i] for i in sel]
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
        sel = self.listbox.curselection()
        if not sel:
            self.log_msg("Nothing selected. Pick at least one terminal.")
            return
        try:
            interval = max(0.3, float(self.interval_var.get()))
        except ValueError:
            self.log_msg("Interval must be a number.")
            return
        targets = [
            (self.targets[i]["pid"], self.targets[i]["label"][:40])
            for i in sel
        ]
        self.active = targets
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
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
