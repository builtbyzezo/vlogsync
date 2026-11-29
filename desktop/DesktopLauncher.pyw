"""Stable Windows shortcut bridge for the versioned VlogSync launcher."""
import ctypes as ct
from ctypes import wintypes as wt
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import traceback
from urllib.request import Request, urlopen
import winreg

HOME = Path(__file__).resolve().parent
STATE = Path(os.environ["LOCALAPPDATA"]) / "VlogSync" / "Desktop"
URL = re.compile(r"http://127\.0\.0\.1:(\d{1,5})/#([A-Za-z0-9_-]{30,})")
USER = ct.WinDLL("user32", use_last_error=True)
KERNEL = ct.WinDLL("kernel32", use_last_error=True)
USER.GetForegroundWindow.restype = wt.HWND
USER.GetWindowThreadProcessId.argtypes = (wt.HWND, ct.POINTER(wt.DWORD))
USER.GetWindowTextW.argtypes = (wt.HWND, wt.LPWSTR, ct.c_int)
USER.IsWindowVisible.argtypes = (wt.HWND,)
USER.IsIconic.argtypes = (wt.HWND,)
USER.ShowWindow.argtypes = (wt.HWND, ct.c_int)
USER.SetForegroundWindow.argtypes = (wt.HWND,)
USER.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
KERNEL.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
KERNEL.OpenProcess.restype = wt.HANDLE
KERNEL.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
KERNEL.CloseHandle.argtypes = (wt.HANDLE,)
KERNEL.LocalFree.argtypes = (ct.c_void_p,)
ENUM = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
USER.EnumWindows.argtypes = (ENUM, wt.LPARAM)

class Blob(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("data", ct.POINTER(ct.c_char))]

def protect(data, decode=False):
    array = ct.create_string_buffer(data)
    source = Blob(len(data), ct.cast(array, ct.POINTER(ct.c_char)))
    target = Blob()
    dll = ct.WinDLL("crypt32", use_last_error=True)
    args = (ct.byref(source), None, None, None, None, 1, ct.byref(target))
    if not (dll.CryptUnprotectData if decode else dll.CryptProtectData)(*args):
        raise ct.WinError(ct.get_last_error())
    try:
        return ct.string_at(target.data, target.size)
    finally:
        KERNEL.LocalFree(target.data)

def log(line):
    text = URL.sub(r"http://127.0.0.1:\1/#<session>", str(line).rstrip())
    with (STATE/"launcher.log").open("a", encoding="utf-8") as out:
        out.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")

def chrome():
    key_name = r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key_name) as key:
                candidate = Path(winreg.QueryValueEx(key, "")[0].strip('"'))
                if candidate.is_file():
                    return candidate
        except OSError:
            pass
    for path in (Path(os.environ["ProgramFiles"]), Path(os.environ["LOCALAPPDATA"])):
        candidate = path/"Google/Chrome/Application/chrome.exe"
        if candidate.is_file():
            return candidate
    raise RuntimeError("Google Chrome is unavailable.")

def process_path(pid):
    h = KERNEL.OpenProcess(0x1000, False, pid)
    if not h:
        return None
    try:
        name = ct.create_unicode_buffer(32768)
        count = wt.DWORD(len(name))
        return Path(name.value) if KERNEL.QueryFullProcessImageNameW(h,0,name,ct.byref(count)) else None
    finally:
        KERNEL.CloseHandle(h)

def chrome_window(browser):
    matches = []

    @ENUM
    def collect(h, _):
        title = ct.create_unicode_buffer(256)
        if USER.IsWindowVisible(h) and USER.GetWindowTextW(h, title, len(title)) and title.value == "VlogSync":
            pid = wt.DWORD()
            USER.GetWindowThreadProcessId(h, ct.byref(pid))
            if process_path(pid.value) == browser:
                matches.append(h)
        return True

    USER.EnumWindows(collect, 0)
    return matches[0] if len(matches) == 1 else None

def foreground(window):
    if USER.IsIconic(window):
        USER.ShowWindow(window, 9)
    if USER.GetForegroundWindow() != window:
        USER.SetForegroundWindow(window)

def valid_panel(link):
    if not (match := URL.fullmatch(link)):
        return None
    request = Request(f"http://127.0.0.1:{match[1]}/api/state", headers={"X-VlogSync":match[2]})
    try:
        with urlopen(request, timeout=1) as response:
            status = json.load(response)
        if isinstance(status.get("version"), str):
            return status["version"]
    except (OSError, ValueError):
        return None

def link_from_state():
    file = STATE/"panel-session.bin"
    if not file.is_file():
        return ""
    return protect(file.read_bytes(), True).decode()

def open_panel(link, version):
    browser = chrome()
    if window := chrome_window(browser):
        foreground(window)
        log(f"Reused Chrome app window for VlogSync {version}.")
        return
    subprocess.Popen([str(browser), f"--app={link}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until = time.monotonic()+12
    while time.monotonic() < until:
        if window := chrome_window(browser):
            foreground(window)
            (STATE/"chrome-window.id").write_text(str(window), encoding="ascii")
            log(f"Opened VlogSync {version} in Chrome.")
            return
        time.sleep(.25)
    log(f"Chrome was started for VlogSync {version}; window verification timed out.")

def launch():
    proc = None
    with (STATE/"launcher.lock").open("a+b") as lock:
        lock.seek(0)
        deadline = time.monotonic()+25
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise RuntimeError("Another VlogSync launch is still starting.")
                time.sleep(.25)
        link = link_from_state()
        if version := valid_panel(link):
            open_panel(link, version)
            return
        browser = chrome()  # Check availability before starting a controller.
        if stale := chrome_window(browser):
            marker = STATE/"chrome-window.id"
            if not marker.is_file() or marker.read_text(encoding="ascii") != str(stale):
                raise RuntimeError("Close the unidentified VlogSync Chrome window before starting a new controller.")
            USER.PostMessageW(stale, 0x0010, 0, 0)
            until = time.monotonic()+5
            while chrome_window(browser) and time.monotonic()<until:
                time.sleep(.25)
            if chrome_window(browser):
                raise RuntimeError("The old managed Chrome window did not close.")
        env = os.environ | {"VLOGSYNC_SHORTCUT_MANAGED":"1",
            "BROWSER":f'"{sys.executable}" "{Path(__file__).resolve()}" --open %s &'}
        launcher = HOME/"Launch VlogSync.cmd"
        if not launcher.is_file():
            raise RuntimeError("The shared VlogSync launcher is missing.")
        cmd = os.environ.get("ComSpec", "cmd.exe")
        proc = subprocess.Popen(f'"{cmd}" /d /c ""{launcher}""', cwd=HOME, env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW,
                                text=True, encoding="utf-8", errors="replace")
        ready = threading.Event()
        urls = []

        def capture():
            for line in proc.stdout:
                if match := URL.fullmatch(line.strip()):
                    urls.append(match[0])
                    ready.set()
                log(line)
            ready.set()

        reader = threading.Thread(target=capture, daemon=True)
        reader.start()
        if not ready.wait(20) or not urls:
            if proc.poll() is None:
                # Preserve a slow but valid controller and its log rather than killing it.
                log("Controller has not reported its URL yet. Continuing to wait.")
                ready.wait(40)
            if not urls:
                raise RuntimeError("VlogSync did not report a local session. See launcher.log.")
        link = urls[0]
        version = valid_panel(link)
        if not version:
            raise RuntimeError("The new local VlogSync panel failed its readiness check.")
        tmp = STATE/"panel-session.new"
        tmp.write_bytes(protect(link.encode()))
        tmp.replace(STATE/"panel-session.bin")
        open_panel(link, version)
    if proc:
        code = proc.wait()
        reader.join(timeout=5)
        log(f"Controller exited with code {code}.")

def main():
    STATE.mkdir(parents=True, exist_ok=True)
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--open":
            link = sys.argv[2]
            if valid_panel(link):
                launch()
        else:
            launch()
    except Exception:
        log(traceback.format_exc())
        USER.MessageBoxW(0, f"VlogSync could not open. See diagnostic log:\n{STATE/'launcher.log'}", "VlogSync", 0x10)

if __name__ == "__main__":
    main()
