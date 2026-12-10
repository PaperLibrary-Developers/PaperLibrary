"""Drive only the temporary fixture's Inno Setup windows using native Windows messages."""
import ctypes
from ctypes import wintypes as w
from pathlib import Path
import subprocess
import time


class Windows:
    def __init__(self):
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        cb = self.callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)

        def bind(name, result, *args):
            func = getattr(user32, name)
            func.restype, func.argtypes = result, args
            return func

        self.top = bind("EnumWindows", w.BOOL, cb, w.LPARAM)
        self.children = bind("EnumChildWindows", w.BOOL, w.HWND, cb, w.LPARAM)
        self.visible = bind("IsWindowVisible", w.BOOL, w.HWND)
        self.enabled = bind("IsWindowEnabled", w.BOOL, w.HWND)
        self.pid = bind("GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
        self.cls = bind("GetClassNameW", ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
        self.ident = bind("GetDlgCtrlID", ctypes.c_int, w.HWND)
        self.post = bind("PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        self.msg = bind("SendMessageTimeoutW", w.LPARAM, w.HWND, w.UINT, w.WPARAM, w.LPARAM,
                        w.UINT, w.UINT, ctypes.POINTER(ctypes.c_size_t))

    def handles(self, parent=None):
        found = []
        callback = self.callback(lambda h, _: (found.append(h) or True) if self.visible(h) else True)
        if parent is None:
            self.top(callback, 0)
        else:
            self.children(parent, callback, 0)
        return found

    def owner(self, h):
        pid = w.DWORD()
        self.pid(h, ctypes.byref(pid))
        return pid.value

    def kind(self, h):
        buf = ctypes.create_unicode_buffer(256)
        self.cls(h, buf, len(buf))
        return buf.value

    def caption(self, h):
        buf = ctypes.create_unicode_buffer(2048)
        self.msg(h, 0x000D, len(buf), ctypes.addressof(buf), 2, 150, None)  # WM_GETTEXT
        return buf.value

    def set_path(self, h, path):
        buf = ctypes.create_unicode_buffer(str(path))
        self.msg(h, 0x000C, 0, ctypes.addressof(buf), 2, 1000, None)  # WM_SETTEXT
        if Path(self.caption(h)) != path:
            raise RuntimeError("The installer did not accept the typed destination")


def setup_child(pid, root):
    # Inno extracts a child process. Do not ever drive a different setup.
    cmd = f"""$n={int(pid)}; for ($i=0;$i -lt 5 -and $n -gt 0;$i++) {{
        if ($n -eq {int(root)}) {{exit 0}}; $p=Get-CimInstance Win32_Process -Filter "ProcessId=$n";
        if (!$p) {{break}}; $n=$p.ParentProcessId }}; exit 1"""
    return subprocess.run(["powershell.exe", "-NoProfile", "-Command", cmd],
                          check=False, timeout=20).returncode == 0


def relocate(setup, old, target, approve):
    ui = Windows()
    proc = subprocess.Popen([str(setup), "/SP-", "/NORESTART", "/TASKS=", "/DIR=" + str(old)])
    pid, checked = None, {}
    edited = answered = finished = False
    state = ""
    try:
        deadline = time.monotonic() + 150
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(.4)
            top = ui.handles()
            if pid is None:
                for h in top:
                    if ui.kind(h) == "TWizardForm":
                        candidate = ui.owner(h)
                        if candidate not in checked:
                            checked[candidate] = setup_child(candidate, proc.pid)
                        if checked[candidate]:
                            pid = candidate
                            break
                continue
            for h in [v for v in top if ui.owner(v) == pid and ui.enabled(v)]:
                items = [(i, ui.kind(i), ui.caption(i)) for i in ui.handles(h)]
                state = str([(k, t[:180]) for _, k, t in items if t])[:1200]
                btns = [(i, t.replace("&", "")) for i, k, t in items
                        if k.lower().endswith("button") and ui.enabled(i)]
                if ui.kind(h) != "TWizardForm":
                    msg = "\n".join(t for _, _, t in items).lower()
                    if str(old).lower() in msg and str(target).lower() in msg:
                        if not edited or answered:
                            raise RuntimeError("Unexpected relocation prompt: " + state)
                        btn = next((i for i, t in btns if ui.ident(i) == (6 if approve else 7)
                                    or t in (("Yes", "是", "是(Y)") if approve else ("No", "否", "否(N)"))), None)
                        if not btn:
                            raise RuntimeError("Missing Yes/No buttons: " + state)
                        ui.post(btn, 0x00F5, 0, 0)  # BM_CLICK
                        answered = True
                    elif answered and not approve:
                        # Dismiss preparation error, then confirm exit from this wizard.
                        btn = next((i for i, t in btns if ui.ident(i) in (1, 6)
                                    or t in ("OK", "确定", "Yes", "是", "是(Y)")), None)
                        if btn:
                            ui.post(btn, 0x00F5, 0, 0)
                    continue
                if answered and not approve:
                    ui.post(h, 0x0010, 0, 0)  # WM_CLOSE
                    continue
                if not edited:
                    for i, kind, value in items:
                        if "edit" in kind.lower() and Path(value) == old:
                            ui.set_path(i, target)
                            edited = True
                            break
                for btn, title in btns:
                    if title.startswith(("完成", "Finish")):
                        if not answered:
                            raise RuntimeError("Missing confirmation before finish")
                        if finished:
                            continue
                        # The only item on the completion page is "open PaperLibrary".
                        # Turn it off, just as an operator would, before finishing.
                        for ck, kind, _ in items:
                            if kind == "TNewCheckListBox":
                                ui.msg(ck, 0x0186, 0, 0, 2, 150, None)  # LB_SETCURSEL
                                ui.post(ck, 0x0100, 32, 0)
                                ui.post(ck, 0x0101, 32, 0)
                        finished = True
                    elif not title.startswith(("下一步", "Next", "安装", "Install")):
                        continue
                    ui.post(btn, 0x00F5, 0, 0)
                    break
        if proc.poll() is None or not edited or not answered or (approve and (not finished or proc.returncode)):
            raise RuntimeError(f"Unexpected wizard result: {edited=} {answered=} {finished=} "
                               f"exit={proc.returncode}: {state}")
    finally:
        if proc.poll() is None:
            subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(proc.pid)], check=False, timeout=15)
            proc.wait(timeout=15)
