"""
Terminal Auto-Enter  —  targeted, zero-interruption Enter sender for Claude Code.

Plain PowerShell / CMD windows are classic Windows consoles. This app injects an
Enter keypress DIRECTLY into each selected console's input buffer using
AttachConsole + WriteConsoleInput. That means:

  * It only touches the terminals YOU pick (2, 3, however many).
  * It NEVER steals focus. You can browse, type, watch videos while it runs.
  * Enter goes into the console input buffer regardless of which window is active.

Pick your Claude terminals from the list, set an interval, hit Start.
"""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk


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

# For reading another process's current working directory out of its PEB.
ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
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
    Each item: {pid, label, kind}. `pid` is what send_enter_to_pid() needs.
    """
    procs = snapshot_processes()
    children = {}
    for cpid, (_n, parent) in procs.items():
        children.setdefault(parent, []).append(cpid)

    def under_terminal(pid, maxdepth=8):
        p = pid
        for _ in range(maxdepth):
            _n, parent = procs.get(p, ("", 0))
            if not parent or parent == p:
                return False
            if procs.get(parent, ("", 0))[0] in TERMINAL_HOSTS:
                return True
            p = parent
        return False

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

    # --- Windows Terminal tabs ---
    for pid, (name, _parent) in procs.items():
        if name in SHELL_NAMES and under_terminal(pid):
            title = _console_title(pid).strip()
            fg_pid = deepest_child(pid)
            fg_name = procs.get(fg_pid, ("", 0))[0]
            fg = fg_name[:-4] if fg_name.endswith(".exe") else fg_name
            cwd = short_cwd(get_process_cwd(fg_pid))
            shell = name[:-4]
            parts = [f"WT {shell}"]
            if cwd:
                parts.append(cwd)
            if title and title.lower() not in ("windows powershell", "command prompt"):
                parts.append(f"'{title[:35]}'")
            if fg and fg_pid != pid:
                parts.append(f"[{fg}]")
            targets.append({"pid": pid, "label": "  ".join(parts), "kind": "wt"})
            seen.add(pid)

    # --- Classic console windows ---
    for c in find_console_windows():
        if c["client_pid"] in seen:
            continue
        fg_pid = deepest_child(c["client_pid"])
        cwd = short_cwd(get_process_cwd(fg_pid))
        parts = ["Console"]
        if cwd:
            parts.append(cwd)
        parts.append(f"'{c['title'][:35]}'")
        targets.append(
            {"pid": c["client_pid"], "label": "  ".join(parts), "kind": "classic"}
        )
        seen.add(c["client_pid"])

    targets.sort(key=lambda t: (t["kind"] != "wt", t["pid"]))
    return targets


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root):
        self.root = root
        self.running = False
        self.worker = None
        self.stop_evt = threading.Event()
        self.targets = []  # parallel to listbox rows: dicts {pid,label,kind}

        root.title("Terminal Auto-Enter")
        root.geometry("660x470")
        root.minsize(520, 400)
        try:
            root.iconbitmap(resource_path("assets", "icon.ico"))
        except Exception:
            pass

        pad = {"padx": 8, "pady": 4}

        top = ttk.Frame(root)
        top.pack(fill="x", **pad)
        ttk.Label(
            top,
            text="Select the Claude terminals to feed Enter (Ctrl/Shift-click for multiple):",
        ).pack(anchor="w")

        mid = ttk.Frame(root)
        mid.pack(fill="both", expand=True, **pad)
        self.listbox = tk.Listbox(mid, selectmode=tk.MULTIPLE, activestyle="none")
        self.listbox.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(mid, command=self.listbox.yview)
        sb.pack(side="right", fill="y")
        self.listbox.config(yscrollcommand=sb.set)

        ctl = ttk.Frame(root)
        ctl.pack(fill="x", **pad)
        ttk.Button(ctl, text="Refresh list", command=self.refresh).pack(side="left")
        ttk.Label(ctl, text="   Interval (sec):").pack(side="left")
        self.interval_var = tk.StringVar(value="3")
        ttk.Entry(ctl, textvariable=self.interval_var, width=6).pack(side="left")
        self.topmost_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            ctl, text="Always on top", variable=self.topmost_var,
            command=self.toggle_topmost,
        ).pack(side="left", padx=8)

        run = ttk.Frame(root)
        run.pack(fill="x", **pad)
        self.start_btn = ttk.Button(run, text="▶ Start", command=self.toggle)
        self.start_btn.pack(side="left")
        self.status = ttk.Label(run, text="Stopped", foreground="#888")
        self.status.pack(side="left", padx=10)

        ttk.Label(root, text="Activity:").pack(anchor="w", padx=8)
        self.log = tk.Text(root, height=6, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=False, padx=8, pady=(0, 8))

        self.toggle_topmost()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    def toggle_topmost(self):
        self.root.attributes("-topmost", self.topmost_var.get())

    def log_msg(self, msg):
        self.log.config(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def refresh(self):
        prev = {self.targets[i]["pid"] for i in self.listbox.curselection()}
        self.targets = find_targets()
        self.listbox.delete(0, "end")
        for t in self.targets:
            self.listbox.insert("end", f"pid {t['pid']:<7} {t['label']}")
        # re-select previously selected pids if still present
        for i, t in enumerate(self.targets):
            if t["pid"] in prev:
                self.listbox.selection_set(i)
        wt = sum(1 for t in self.targets if t["kind"] == "wt")
        cc = len(self.targets) - wt
        self.log_msg(f"Found {len(self.targets)} terminal(s): {wt} WT tab(s), {cc} classic.")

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
        self.stop_evt.clear()
        self.running = True
        self.start_btn.config(text="■ Stop")
        self.status.config(text=f"Running → {len(targets)} terminal(s)", foreground="#2a7")
        self.log_msg(f"Started. Enter every {interval}s to {len(targets)} terminal(s).")
        self.worker = threading.Thread(
            target=self._loop, args=(targets, interval), daemon=True
        )
        self.worker.start()

    def stop(self):
        self.stop_evt.set()
        self.running = False
        self.start_btn.config(text="▶ Start")
        self.status.config(text="Stopped", foreground="#888")
        self.log_msg("Stopped.")

    def _loop(self, targets, interval):
        while not self.stop_evt.is_set():
            for pid, title in targets:
                ok = send_enter_to_pid(pid)
                if not ok:
                    self.root.after(
                        0, self.log_msg,
                        f"⚠ pid {pid} ({title}) not reachable — tab closed? Refresh.",
                    )
            self.stop_evt.wait(interval)

    def on_close(self):
        self.stop_evt.set()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
