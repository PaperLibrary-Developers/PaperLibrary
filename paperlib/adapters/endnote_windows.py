"""Create a library through EndNote 2025 on a private Windows desktop."""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

from paperlib.adapters.endnote import EndNoteReadError, read_library


_SETTINGS = r"SOFTWARE\ISI ResearchSoft\EndNote"
_RECENT_KEY = _SETTINGS + r"\Recent Libraries"


class _Startup(c.Structure):
    _fields_ = [
        ("size", w.DWORD), ("reserved", w.LPWSTR), ("desktop", w.LPWSTR), ("title", w.LPWSTR),
        ("x", w.DWORD), ("y", w.DWORD), ("width", w.DWORD), ("height", w.DWORD),
        ("xchars", w.DWORD), ("ychars", w.DWORD), ("fill", w.DWORD), ("flags", w.DWORD),
        ("show", w.WORD), ("reserved_size", w.WORD), ("reserved_bytes", c.c_void_p),
        ("stdin", w.HANDLE), ("stdout", w.HANDLE), ("stderr", w.HANDLE),
    ]


class _Process(c.Structure):
    _fields_ = [("handle", w.HANDLE), ("thread", w.HANDLE), ("pid", w.DWORD), ("tid", w.DWORD)]


def _bind(dll, name, result, *args):
    function = getattr(dll, name)
    function.argtypes = args
    function.restype = result
    return function


def _installation():
    import winreg

    programs = [Path(os.environ[key]) / "EndNote 2025" / "EndNote.exe"
                for key in ("ProgramFiles(x86)", "ProgramFiles") if os.environ.get(key)]
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\EndNote.exe",
                                    access=winreg.KEY_READ | view) as key:
                    programs.append(Path(winreg.QueryValue(key, None)))
            except OSError:
                continue
    executable = next((path for path in programs if path.is_file()), None)
    if executable is None:
        raise EndNoteReadError("未找到 EndNote 2025，请先在本机安装该版本")
    # Give EndNote an explicit, disposable startup library to avoid opening its last-used library.
    examples = Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Documents" / "EndNote" / "Examples"
    sample = examples / "Sample_Library_2025.enlx"
    if not sample.is_file():
        raise EndNoteReadError("EndNote 2025 的安装示例库缺失，请修复 EndNote 安装后重试")
    return executable, sample


@contextmanager
def _preserve_desktop_settings(work):
    import winreg

    def recent(key):
        values = {}
        for index in range(winreg.QueryInfoKey(key)[1]):
            name, value, kind = winreg.EnumValue(key, index)
            suffix = name.removeprefix("File")
            if name.startswith("File") and suffix.isascii() and suffix.isdecimal() and isinstance(value, str):
                values[int(suffix)] = (value, kind)
        return values

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RECENT_KEY) as key:
            before = recent(key)
    except FileNotFoundError:
        before = {}

    def placement():
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SETTINGS + r"\Preferences") as key:
                return winreg.QueryValueEx(key, "Window Placement")
        except FileNotFoundError:
            return None

    previous_placement = placement()

    def restore():
        prefix = os.path.normcase(str(work)) + os.sep
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RECENT_KEY, access=winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
                after = recent(key)
                if not any(os.path.normcase(value).startswith(prefix) for value, _ in after.values()):
                    return
                retained = {}
                for entries in (after, before):
                    for _, (value, kind) in sorted(entries.items()):
                        normalized = os.path.normcase(value)
                        if not normalized.startswith(prefix):
                            retained.setdefault(normalized, (value, kind))
                slots = sorted(before.keys() | after.keys())
                for slot, entry in zip(slots, retained.values()):
                    if entry != after.get(slot):
                        value, kind = entry
                        winreg.SetValueEx(key, f"File{slot}", 0, kind, value)
                for slot in slots[len(retained):]:
                    if slot in after:
                        winreg.DeleteValue(key, f"File{slot}")
        except FileNotFoundError:
            pass

    try:
        yield
    finally:
        # EndNote records the temporary paths even on a private desktop. Remove those
        # paths, recover displaced entries and preserve the normal desktop's window position.
        restore()
        try:
            if placement() != previous_placement:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SETTINGS + r"\Preferences",
                                    access=winreg.KEY_SET_VALUE) as key:
                    if previous_placement is None:
                        winreg.DeleteValue(key, "Window Placement")
                    else:
                        value, kind = previous_placement
                        winreg.SetValueEx(key, "Window Placement", 0, kind, value)
        except OSError as exc:  # 权限被策略挡住时别把建库结果吞掉
            print("[endnote] 恢复 EndNote 窗口位置失败：" + str(exc))


class _Session:
    def __init__(self):
        user = c.WinDLL("user32", use_last_error=True)
        kernel = c.WinDLL("kernel32", use_last_error=True)
        self.callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        self.create_desktop = _bind(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, c.c_void_p,
                                    w.DWORD, w.DWORD, c.c_void_p)
        self.close_desktop = _bind(user, "CloseDesktop", w.BOOL, w.HANDLE)
        self.enum_windows = _bind(user, "EnumDesktopWindows", w.BOOL, w.HANDLE, self.callback, w.LPARAM)
        self.enum_children = _bind(user, "EnumChildWindows", w.BOOL, w.HWND, self.callback, w.LPARAM)
        self.visible = _bind(user, "IsWindowVisible", w.BOOL, w.HWND)
        self.is_window = _bind(user, "IsWindow", w.BOOL, w.HWND)
        self.window_pid = _bind(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
        self.window_title = _bind(user, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        self.window_class = _bind(user, "GetClassNameW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        self.control_id = _bind(user, "GetDlgCtrlID", c.c_int, w.HWND)
        self.post = _bind(user, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.send_timeout = _bind(user, "SendMessageTimeoutW", w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM,
                                  w.UINT, w.UINT, c.POINTER(c.c_size_t))
        self.create_process = _bind(kernel, "CreateProcessW", w.BOOL, w.LPCWSTR, w.LPWSTR, c.c_void_p, c.c_void_p,
                                    w.BOOL, w.DWORD, c.c_void_p, w.LPCWSTR, c.POINTER(_Startup), c.POINTER(_Process))
        self.wait = _bind(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
        self.terminate = _bind(kernel, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT)
        self.close_handle = _bind(kernel, "CloseHandle", w.BOOL, w.HANDLE)
        self.desktop = None
        self.process = _Process()

    def start(self, executable, seed):
        name = "PaperLibraryEndNote-" + uuid4().hex
        self.desktop = self.create_desktop(name, None, None, 0, 0x1FF, None)
        if not self.desktop:
            raise c.WinError(c.get_last_error())
        startup = _Startup(size=c.sizeof(_Startup), desktop=name)
        command = c.create_unicode_buffer(subprocess.list2cmdline([str(executable), str(seed)]))
        if not self.create_process(str(executable), command, None, None, False, 0, None, str(seed.parent),
                                   c.byref(startup), c.byref(self.process)):
            raise c.WinError(c.get_last_error())
        self.close_handle(self.process.thread)

    def close(self):
        if self.process.handle:
            if self.wait(self.process.handle, 0) != 0:
                self.terminate(self.process.handle, 1)
                self.wait(self.process.handle, 3000)
            self.close_handle(self.process.handle)
        if self.desktop:
            self.close_desktop(self.desktop)

    def _windows(self, parent=None):
        windows = []

        @self.callback
        def collect(hwnd, _):
            owner = w.DWORD()
            self.window_pid(hwnd, c.byref(owner))
            if owner.value == self.process.pid and self.visible(hwnd):
                name = c.create_unicode_buffer(512)
                title = c.create_unicode_buffer(512)
                self.window_class(hwnd, name, len(name))
                self.window_title(hwnd, title, len(title))
                windows.append((hwnd, name.value, title.value))
            return True

        if parent is None:
            self.enum_windows(self.desktop, collect, 0)
        else:
            self.enum_children(parent, collect, 0)
        return windows

    def _until(self, check, failure, timeout=15):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.wait(self.process.handle, 0) != 0:
            if value := check():
                return value
            time.sleep(0.4)  # EndNote 建库要好几秒，0.1s 轮询只是白烧 CPU
        raise EndNoteReadError(failure)

    def frame(self, path, failure="EndNote 未打开新建的文献库"):
        suffix = " - " + path.name.casefold()
        return self._until(lambda: next((hwnd for hwnd, klass, title in self._windows()
                                         if klass.startswith("Afx:") and title.casefold().endswith(suffix)), None),
                           failure)

    def dialog(self, title=None, *, excluding=None):
        return self._until(lambda: next((hwnd for hwnd, klass, caption in self._windows() if
                                        hwnd != excluding and klass == "#32770" and
                                        (title is None or caption == title)), None), "未能打开 EndNote 对话框")

    def control(self, dialog, kind, identity):
        return self._until(lambda: next((hwnd for hwnd, klass, _ in self._windows(dialog)
                                        if klass == kind and self.control_id(hwnd) == identity), None),
                           "无法识别当前 EndNote 版本的窗口控件")

    def send(self, hwnd, message, wp=0, lp=0):
        result = c.c_size_t()
        if not self.send_timeout(hwnd, message, wp, lp, 0x2, 3000, c.byref(result)):
            raise EndNoteReadError("EndNote 窗口未响应")
        return result.value

    def command(self, hwnd, identity, control=0):
        if not self.post(hwnd, 0x0111, identity, control):  # WM_COMMAND
            raise EndNoteReadError("无法操作 EndNote 窗口")

    def submit(self, dialog, timeout=15):
        self.command(dialog, 1, self.control(dialog, "Button", 1))
        self._until(lambda: not self.is_window(dialog), "EndNote 未接受文件路径或导入选项", timeout=timeout)

    def enter_path(self, dialog, edit_id, path):
        text = c.create_unicode_buffer(str(path))
        self.send(self.control(dialog, "Edit", edit_id), 0x000C, lp=c.addressof(text))  # WM_SETTEXT
        self.submit(dialog)

    def choose(self, dialog, identity, value):
        combo = self.control(dialog, "ComboBox", identity)
        count = self.send(combo, 0x0146)  # CB_GETCOUNT
        if count > 100:
            raise EndNoteReadError("无法读取 EndNote 导入选项")
        for index in range(count):
            length = self.send(combo, 0x0149, index)  # CB_GETLBTEXTLEN
            if length > 4096:
                continue
            text = c.create_unicode_buffer(length + 1)
            self.send(combo, 0x0148, index, c.addressof(text))  # CB_GETLBTEXT
            if text.value.casefold() == value.casefold():
                self.send(combo, 0x014E, index)  # CB_SETCURSEL
                self.send(dialog, 0x0111, identity | (1 << 16), combo)  # CBN_SELCHANGE
                if self.send(combo, 0x0147) == index:  # CB_GETCURSEL
                    return
        raise EndNoteReadError("找不到 EndNote XML 导入选项")

    def finish(self, library, startup_library):
        for hwnd in (library, startup_library):
            if self.is_window(hwnd):
                self.post(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        if self.wait(self.process.handle, 45000) != 0:
            raise EndNoteReadError("EndNote 未完成保存新库")


def _endnote_running():
    if os.name != "nt":
        return False
    try:
        completed = subprocess.run(["tasklist", "/FI", "IMAGENAME eq EndNote.exe", "/NH"],
                                   capture_output=True, text=True, timeout=10, encoding="utf-8",
                                   errors="replace",
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return "endnote.exe" in (completed.stdout or "").casefold()


def create_native_library(path, import_file, expected_count):
    if _endnote_running():
        raise EndNoteReadError("EndNote 已经打开。后台建库需要独占窗口，请先关闭 EndNote 再试")
    executable, sample = _installation()
    # The installed example is copied into temporary storage only to start the application.
    seed = path.parent / "startup" / "Startup.enlx"
    seed.parent.mkdir()
    shutil.copyfile(sample, seed)
    with _preserve_desktop_settings(path.parent):
        session = _Session()
        try:
            session.start(executable, seed)
            startup_frame = session.frame(seed.with_suffix(".enl"),
                                          "无法在后台启动 EndNote。若 EndNote 已打开，请关闭后重试。"
                                          "首次使用请先完成 EndNote 的初始设置。")
            session.command(startup_frame, 57600)  # File > New
            session.enter_path(session.dialog("New Reference Library"), 1001, path)
            library_frame = session.frame(path)
            session.post(startup_frame, 0x0010, 0, 0)  # Close the disposable startup library before importing.
            session.command(library_frame, 32777)  # File > Import > File
            dialog = session.dialog("Import File")
            session.command(dialog, 1097, session.control(dialog, "Button", 1097))
            session.enter_path(session.dialog(excluding=dialog), 1148, import_file)
            session.choose(dialog, 1124, "EndNote generated XML")
            session.choose(dialog, 1125, "Import All")
            session.submit(dialog, timeout=180)

            def imported():
                try:
                    return len(read_library(path)["records"]) == expected_count
                except EndNoteReadError:
                    return False

            session._until(imported, "EndNote 导入的题录数量不符", timeout=90)
            session.finish(library_frame, startup_frame)
        finally:
            session.close()
