# Terminal Auto-Enter

Auto-press **Enter** in as many terminals as you want, on an interval you choose, **without ever stealing focus**. Built for people who run [Claude Code](https://claude.com/claude-code) (or any interactive CLI) in several tabs and are tired of clicking Enter on every prompt.

It injects the Enter keypress **directly into each terminal's input buffer**, so you can keep browsing, typing, and using your PC normally while it keeps confirming prompts in only the tabs you picked.

![status](https://img.shields.io/badge/platform-Windows%2010%2F11-blue) ![python](https://img.shields.io/badge/python-3.8%2B-green) ![license](https://img.shields.io/badge/license-MIT-lightgrey)

## Features

- **Zero interruption.** No focus stealing, no fake global keystrokes. Your other windows are never touched.
- **Never interrupts your typing.** While you are typing in a terminal, its Enter is held back and only resumes a few seconds after your last keystroke (3 by default, set it anywhere from 0.5 to 60 in **resume after … sec**), so a message you are still writing is never submitted for you. The other terminals keep being fed. (Windows Terminal tabs share one window, so typing in any WT tab holds every WT tab; classic consoles are held individually.) Switch it off with **Pause while I type**.
- **Multi-terminal.** Feed 2, 3, or however many terminals at once, each targeted individually.
- **Works with Windows Terminal** (tabbed PowerShell / CMD) **and classic consoles.**
- **Smart tab labels.** Each row shows the shell, the working folder, the tab title, and what is running inside (Claude shows as `[node]`) so you can tell sessions apart.
- **Close terminals from the app.** Select any rows and hit **Kill selected** to close those terminals (and whatever is running inside them) without hunting for the right tab.
- **Runs in the background.** Hide the window and its taskbar button while Auto-Enter keeps working from the Windows notification area.
- **Starts with Windows.** Enable one checkbox to launch the app in the background whenever you sign in.
- **One copy, always.** Launching the app while it is already running just brings that window back, so two copies can never feed the same terminals at once.
- **One-click updates.** Press **Check for updates** and, if there is one, the app downloads and installs the new release for you after you approve it. No background updating, no admin prompt, no reinstall by hand.
- **Simple.** One window: pick tabs, set an interval, Start. Always-on-top is there if you want it, off by default.

## How it works

For each selected terminal the app briefly `AttachConsole()`s to that shell's console, opens its input buffer via `CONIN$`, and `WriteConsoleInput()`s an Enter key event, then detaches. This writes straight into the console's input queue, which is why it needs no focus and never disturbs your other windows. It works on Windows Terminal too, because the injection targets the underlying pseudo-console (ConPTY) input buffer directly.

## Install

**Option A: Installer (recommended)**
Download the latest `TerminalAutoEnter-Setup.exe` from the [Releases](https://github.com/dahbimoad/TerminalAutoEnter/releases) page and run it (next, next, install). Launch it from the Start Menu. Uninstall any time from *Settings > Apps* or the Start Menu uninstaller.

**Option B: Run from source**
Requires [Python 3.8+](https://www.python.org/) (tkinter is included with the standard Windows installer).

```powershell
git clone https://github.com/dahbimoad/TerminalAutoEnter.git
cd TerminalAutoEnter
# double-click "Start Auto-Enter.bat", or:
pythonw auto_enter.pyw
```

## Usage

1. Open your terminals and start your Claude sessions (as many tabs as you like).
2. Launch **Terminal Auto-Enter**.
3. Click **Refresh**. Each row is one terminal, for example:
   ```
   pid 4156   WT powershell   Desktop\My Project   'building the app'   [node]
   ```
4. `Ctrl`/`Shift`-click to select the terminals you want fed.
5. Set the interval in seconds (default 3) and click **Start**.

It now taps Enter only in those terminals. Click **Stop** any time. Opened or closed tabs? Click **Refresh** again.

While you are typing in a terminal, that terminal's Enter waits: it resumes 3 seconds after your last keystroke, so a message you are still writing is never submitted mid-sentence. The other terminals keep being fed. Change the wait in the **resume after … sec** box next to the switch (0.5 to 60 seconds; press Enter or Tab to apply, it works while running and is remembered). Untick **Pause while I type** to turn this off.

Click **Run in background** to hide the window completely from the taskbar. Click the app icon in the Windows notification area to reopen it, or right-click that icon and choose **Exit** to close the app completely. Auto-Enter continues running while the window is hidden.

Enable **Start with Windows** to launch the app automatically when you sign in. Automatic launches start in the notification area without opening the main window. Disable the checkbox to remove the startup entry.

Only one copy of Auto-Enter ever runs. Starting it again (from the desktop, the Start menu, or by double-clicking the exe) brings the copy that is already running back to the front instead of opening a second window, so a hidden startup copy can never end up fighting a second one over the hotkey or feeding your terminals twice.

### Updates

Updates happen when you ask for them, never on their own. Press **Check for updates** in the top-right corner. If a newer release exists you get a window showing what changed, and nothing is downloaded or installed until you press **Update now**. Then the app fetches that release's installer, runs it silently over the top (per-user install, so no admin prompt), and starts the new build, back in the notification area if that is where it was.

**Later** closes the window and changes nothing. Ticking **Skip this version** stops the automatic check mentioning that one release again; pressing the button yourself always shows it.

Tick **check automatically** next to the version number if you want the app to look for a release once a day by itself. It is off by default, and turning it on only automates the *looking*: an update is still installed only after you press **Update now**. (The setting lives in `AutoUpdateCheck` under `HKEY_CURRENT_USER\Software\TerminalAutoEnter`.)

A copy run from source or as the standalone exe cannot be replaced by the installer, so those get the download page instead.

To close terminals you are done with, select them and click **Kill selected**. It asks for confirmation, then terminates each shell and everything running inside it, so anything unsaved in those terminals is lost.

> Tip: the **working folder** shown in each row is usually the clearest way to tell two Claude sessions apart.

## Build the installer yourself

Requires Python 3.8+, [PyInstaller](https://pyinstaller.org/) (`pip install pyinstaller`), and [Inno Setup 6](https://jrsoftware.org/isinfo.php) (`winget install JRSoftware.InnoSetup`).

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

This bundles `auto_enter.pyw` into a standalone `dist\TerminalAutoEnter.exe` and compiles `installer\Output\TerminalAutoEnter-Setup-*.exe`.

## Requirements

- Windows 10 or 11
- Python 3.8+ (only for running from source; the installer bundles everything)

## Notes

- Sending Enter to a terminal that is not at a prompt just submits a blank line, which is harmless.
- If a tab shows no title right after opening, give it a few seconds and click Refresh (shells take a moment to report their title).

## License

[MIT](LICENSE) © Moad Dahbi

Built and published by [iSoutien](https://isoutien.com).
