"""EndNote connections and selected-reference export."""
from __future__ import annotations

import json
import os
import subprocess
from ipaddress import ip_address

from paperlib.adapters.endnote import EndNoteReadError, format_endnote
from paperlib.util import now_iso


def _local(ctx):
    if ip_address(ctx.handler.client_address[0]).is_loopback:
        return True
    ctx.fail(403, "EndNote 连接只能在这台运行 PaperLibrary 的电脑上管理")
    return False


def sources(ctx):
    if _local(ctx):
        return ctx.json(200, {"ok": True, **ctx.services.endnote.list()})


def _selection(ctx, ids):
    if not isinstance(ids, list) or not ids or not all(isinstance(pid, str) and pid for pid in ids):
        ctx.fail(400, "请选择要导出的文献")
        return None
    wanted = list(dict.fromkeys(ids))
    store = ctx.services.db
    papers = [paper for pid in wanted if (paper := store.find_paper(pid)) is not None]
    if not papers:
        ctx.fail(404, "找不到要导出的文献")
        return None
    return papers, len(wanted) - len(papers)


def export_refs(ctx):
    body = ctx.read_json(limit=1024 * 1024)
    selected = _selection(ctx, body.get("ids") if isinstance(body, dict) else None)
    if selected is None:
        return None
    papers, missing = selected
    return ctx.json(200, {"ok": True, "content": format_endnote(papers),
                          "filename": f"PaperLibrary-EndNote-{now_iso()[:10]}.enw",
                          "count": len(papers), "missing": missing})


def create(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json(limit=1024 * 1024)
    if not isinstance(body, dict) or set(body) != {"path", "ids"}:
        return ctx.fail(400, "请提供保存路径和要入库的文献")
    path = body["path"]
    if not isinstance(path, str) or not path or len(path) > 32767 or "\0" in path:
        return ctx.fail(400, "请选择有效的 EndNote .enl 保存位置")
    selected = _selection(ctx, body["ids"])
    if selected is None:
        return None
    papers, missing = selected
    try:
        result = ctx.services.endnote.create_library(path, papers)
    except (EndNoteReadError, OSError, RuntimeError, ValueError) as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(201, {"ok": True, "missing": missing, **result, **ctx.services.endnote.list()})


def connect(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json()
    if not isinstance(body, dict) or set(body) not in ({"path"}, {"paths"}):
        return ctx.fail(400, "请提供 EndNote 文件、文件夹或文件路径列表")
    if "paths" in body and (not isinstance(body["paths"], list) or
                            not all(isinstance(path, str) for path in body["paths"])):
        return ctx.fail(400, "文件路径列表格式不正确")
    try:
        result = ctx.services.endnote.connect(**body)
    except (EndNoteReadError, OSError, RuntimeError, ValueError) as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, **result, **ctx.services.endnote.list()})


def update(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json()
    if not isinstance(body, dict):
        return ctx.fail(400, "请求必须是对象")
    action = body.pop("action", "")
    if not isinstance(action, str) or action not in ("sync", "restore", "disconnect", "reconnect", "relocate"):
        return ctx.fail(400, "未知的 EndNote 操作")
    allowed = {"path"} if action == "relocate" else set()
    unexpected = [key for key in body if key not in allowed]
    if unexpected:
        return ctx.fail(400, "多余的参数：" + "、".join(unexpected))
    try:
        ctx.services.endnote.action(ctx.params["id"], action, **body)
    except (EndNoteReadError, OSError, RuntimeError, TypeError, ValueError) as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, **ctx.services.endnote.list()})


def pick(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json(limit=4096)
    if (not isinstance(body, dict) or set(body) - {"multiple", "save"} or
            any(type(value) is not bool for value in body.values()) or (body.get("multiple") and body.get("save"))):
        return ctx.fail(400, "文件选择参数不正确")
    if os.name != "nt":
        return ctx.fail(501, "请填写 .enl 文件的完整路径")
    selection = """
$dialog = [Windows.Forms.OpenFileDialog]::new()
$dialog.Title = 'EndNote (.enl)'
$dialog.Multiselect = $false
$accept = { $dialog.FileNames }
"""
    if body.get("save"):
        selection = """
$dialog = [Windows.Forms.SaveFileDialog]::new()
$dialog.Title = 'Create EndNote library'
$dialog.FileName = 'PaperLibrary-EndNote.enl'
$dialog.DefaultExt = 'enl'
$dialog.OverwritePrompt = $false
$dialog.CheckPathExists = $true
$accept = { $dialog.FileName }
"""
    elif body.get("multiple"):
        selection = selection.replace("$false", "$true")
    script = """
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class EndNotePickerWindow
{
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr hwnd, uint command);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool SetWindowPos(
        IntPtr hwnd, IntPtr insertAfter, int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);

    public static bool Raise(IntPtr owner)
    {
        const uint GW_ENABLEDPOPUP = 6;
        const uint SWP_KEEP_RECT_NO_ACTIVATE = 0x13;
        IntPtr popup = GetWindow(owner, GW_ENABLEDPOPUP);
        if (popup == IntPtr.Zero || popup == owner || !IsWindowVisible(popup)) return false;
        if (!SetWindowPos(popup, new IntPtr(-1), 0, 0, 0, 0, SWP_KEEP_RECT_NO_ACTIVATE)) return false;
        SetForegroundWindow(popup);
        return true;
    }
}
'@
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$owner = [Windows.Forms.Form]::new()
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
""" + selection + """
$dialog.Filter = 'EndNote library (*.enl)|*.enl'
$dialog.RestoreDirectory = $true
$paths = @()
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 50
$timer.add_Tick({ if ([EndNotePickerWindow]::Raise($owner.Handle)) { $timer.Stop() } })
try {
    $owner.Show()
    $timer.Start()
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) { $paths = @(& $accept) }
} finally { $timer.Dispose(); $dialog.Dispose(); $owner.Dispose() }
ConvertTo-Json -InputObject $paths -Compress
"""
    try:
        completed = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-Command", script],
                                   capture_output=True, check=True, timeout=120,
                                   encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
        paths = json.loads(completed.stdout)
        if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
            raise ValueError("invalid picker response")
    except (OSError, subprocess.SubprocessError, ValueError):
        return ctx.fail(500, "无法打开文件选择窗口，请填写 .enl 文件的完整路径")
    return ctx.json(200, {"ok": True, "path": paths[0] if paths else "", "paths": paths})
