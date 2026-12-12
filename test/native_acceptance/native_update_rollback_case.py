"""Isolated failed-candidate fixture and native rollback assertions for Windows CI.

Only the throwaway candidate ZIP misreports /api/version. Its launchers, helper,
manifest version and the checkout under test remain unchanged. The original ZIP
is used independently as the healthy retry. Nothing here installs a release.
"""
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import time
import zipfile

ENDPOINT = "paperlib/api/system.py"
REPORTED = b'"version": info["version"],'
WRONG = b'"version": "rollback-acceptance-bad-version",'
MARKER = "rollback-acceptance-candidate-only.txt"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def make_candidate(original: Path, dest: Path) -> None:
    """Create a bad *runtime report*, not a broken signature or staging error."""
    require(original.resolve() != dest.resolve(), "refusing to rewrite original ZIP")
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(dest, "x") as dst:
        require(src.namelist().count(ENDPOINT) == 1 and MARKER not in src.namelist(),
                "Unexpected package contents")
        for info in src.infolist():
            if info.filename == ENDPOINT:
                code = src.read(info)
                require(code.count(REPORTED) == 1, "Version route changed: update the test fixture")
                dst.writestr(info, code.replace(REPORTED, WRONG))
            else:
                # The packaged embedded runtime can contain large binary files.
                with src.open(info) as reader, dst.open(info, "w") as writer:
                    shutil.copyfileobj(reader, writer, 1024 * 1024)
        dst.writestr(MARKER, "temporary candidate only\n")


def check_result(app: Path, state: dict, journal: dict, old_version: str, new_version: str) -> int:
    """Reject false positives such as a network error, fake rollback or wrong app."""
    for record in (state, journal):
        require(record.get("product") == "PaperLibrary"
                and record.get("phase") == "failed"
                and record.get("code") == "health-version"
                and record.get("fromVersion") == old_version
                and record.get("version") == new_version, f"unexpected transaction: {record!r}")
    bad, restored = state.get("launchedPid", 0), state.get("oldLaunchedPid", 0)
    require(bad > 0 and restored > 0 and bad != restored and journal.get("launchedPid") == bad
            and state.get("restored") is True and state.get("recovered") is True
            and state.get("healthChecks", 0) > 0, f"incomplete rollback: {state!r}")
    require(json.loads((app / "version.json").read_text("utf-8-sig"))["version"] == old_version
            and not (app / MARKER).exists()
            and WRONG not in (app / ENDPOINT).read_bytes(), "candidate files survived rollback")
    updates = app / "data" / "updates"
    require(not (updates / "install.lock").exists(), "rollback left a live install lock")
    snapshot = (app / "data" / "backups" / ("update-" + new_version)).resolve()
    require(Path(state["dataBackupDir"]).resolve() == snapshot, "snapshot outside test library")
    record = json.loads((snapshot / "data-backup.json").read_text("utf-8-sig"))
    items = {e["name"]: e["sha256"] for e in record["items"]}
    require(record.get("databaseIncluded") is True and "library.db" in items,
            "no identifiable database snapshot")
    # The restored client is waiting in its native notice, before reopening its DB.
    for name, digest in items.items():
        require(name in {"library.db", "library.db-shm", "library.db-wal", "prefs.json",
                         "settings.json", "sources.json", "library.db-journal", "websearch.json"},
                f"unexpected backup entry {name!r}")
        require(hashlib.sha256((snapshot / name).read_bytes()).hexdigest() == digest
                and hashlib.sha256((app / "data" / name).read_bytes()).hexdigest() == digest,
                f"restored data differs from pre-swap backup: {name}")
    return restored


def rollback_notice_matches(content: str, button_labels, state: dict):
    """Match only the two launcher notices for this previously verified transaction."""
    if (state.get("code") != "health-version" or state.get("phase") != "failed"
            or state.get("restored") is not True or state.get("recovered") is not True):
        return False
    if len(button_labels) != 1 or button_labels[0].strip().replace("&", "").casefold() not in ("ok", "确定"):
        return False
    # LauncherCore.NoticeSuffix uses the persisted reason and optional log path.
    detailed = "上次更新未完成，已恢复旧版本。\n原因：health-version"
    if state.get("log"):
        detailed += "\n日志：" + state["log"]
    return content.strip().replace("\r\n", "\n") in (detailed, "上次更新未完成，已恢复旧版本并重新启动。")


def dismiss_rollback_notice(app: Path, pid: int, state: dict):
    """Press OK only on the *restored* test launcher's specific rollback warning."""
    require(os.name == "nt" and pid > 0, "Windows test process required")
    k32, u32 = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32", use_last_error=True)
    HWND, UINT, DWORD = wintypes.HWND, wintypes.UINT, wintypes.DWORD
    WPARAM, LPARAM = ctypes.c_size_t, ctypes.c_ssize_t
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, LPARAM)

    def sig(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, list(args)
        return fn

    open_process = sig(k32, "OpenProcess", wintypes.HANDLE, DWORD, wintypes.BOOL, DWORD)
    query = sig(k32, "QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE, DWORD,
                wintypes.LPWSTR, ctypes.POINTER(DWORD))
    close = sig(k32, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
    enum = sig(u32, "EnumWindows", wintypes.BOOL, enum_callback, LPARAM)
    children = sig(u32, "EnumChildWindows", wintypes.BOOL, HWND, enum_callback, LPARAM)
    thread_pid = sig(u32, "GetWindowThreadProcessId", DWORD, HWND, ctypes.POINTER(DWORD))
    class_name = sig(u32, "GetClassNameW", ctypes.c_int, HWND, wintypes.LPWSTR, ctypes.c_int)
    send_timeout = sig(u32, "SendMessageTimeoutW", LPARAM, HWND, UINT, WPARAM, LPARAM, UINT,
                       UINT, ctypes.POINTER(WPARAM))
    post = sig(u32, "PostMessageW", wintypes.BOOL, HWND, UINT, WPARAM, LPARAM)

    handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    require(handle, f"restored launcher is not live (pid {pid})")
    try:
        image = ctypes.create_unicode_buffer(32768)
        size = DWORD(len(image))
        require(query(handle, 0, image, ctypes.byref(size))
                and Path(image.value).resolve() == (app / "PaperLibrary.exe").resolve(),
                "will not operate a window outside the disposable application")

        def matches_class(hwnd, cls):
            buf = ctypes.create_unicode_buffer(120)
            return class_name(hwnd, buf, len(buf)) > 0 and buf.value.casefold() == cls.casefold()

        def belongs(hwnd):
            owner = DWORD()
            return thread_pid(hwnd, ctypes.byref(owner)) and owner.value == pid

        def windows(parent=None):
            handles = []
            @enum_callback
            def collect(hwnd, _):
                handles.append(hwnd)
                return True
            if parent is None:
                enum(collect, 0)
            else:
                children(parent, collect, 0)
            return handles

        def label(hwnd):
            buf, result = ctypes.create_unicode_buffer(4096), WPARAM()
            # WM_GETTEXT is system-marshalled for another process's Static controls.
            if not send_timeout(hwnd, 0x000D, len(buf), ctypes.addressof(buf),
                                0x0002, 1000, ctypes.byref(result)):
                return ""
            return buf.value

        deadline = time.monotonic() + 60
        observed = set()
        while time.monotonic() < deadline:
            for hwnd in windows():
                if not belongs(hwnd):
                    continue
                child_windows = [child for child in windows(hwnd) if belongs(child)]
                content = " ".join(label(child) for child in child_windows
                                   if matches_class(child, "Static"))
                diagnostic = (matches_class(hwnd, "#32770"), label(hwnd), content,
                              tuple(label(child) for child in child_windows))
                if diagnostic not in observed:
                    observed.add(diagnostic)
                    print("Restored launcher window:", repr(diagnostic), flush=True)
                if not matches_class(hwnd, "#32770"):
                    continue
                # The real Windows CI dialog uses an OK-labelled child but
                # GetDlgItem(IDOK) did not resolve it. Match its sole button
                # by text and ownership, then send the native button click.
                buttons = [child for child in child_windows if matches_class(child, "Button")]
                if rollback_notice_matches(content, [label(button) for button in buttons], state):
                    require(post(buttons[0], 0x00F5, 0, 0), "cannot acknowledge rollback notice")
                    print("Acknowledged verified rollback dialog", flush=True)
                    return
            time.sleep(.15)
        raise RuntimeError(f"did not find expected rollback warning on restored launcher PID {pid}")
    finally:
        close(handle)
