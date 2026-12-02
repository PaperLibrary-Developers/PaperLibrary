"""Local EndNote connection endpoints."""
from __future__ import annotations

import os
import subprocess
from ipaddress import ip_address

from paperlib.adapters.endnote import EndNoteReadError


def _local(ctx):
    if ip_address(ctx.handler.client_address[0]).is_loopback:
        return True
    ctx.fail(403, "请在运行 Nexus 的本机管理 EndNote 连接")
    return False


def sources(ctx):
    if _local(ctx):
        return ctx.json(200, {"ok": True, **ctx.services.endnote.list()})


def connect(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json() or {}
    try:
        source_id = ctx.services.endnote.connect(body.get("path") if isinstance(body, dict) else None)
    except (EndNoteReadError, OSError, RuntimeError) as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, "id": source_id, **ctx.services.endnote.list()})


def update(ctx):
    if not _local(ctx):
        return None
    body = ctx.read_json() or {}
    if not isinstance(body, dict):
        return ctx.fail(400, "请求必须是对象")
    try:
        action = body.pop("action", "")
        ctx.services.endnote.action(ctx.params["id"], action, **body)
    except (EndNoteReadError, OSError, RuntimeError, TypeError) as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, **ctx.services.endnote.list()})


def pick(ctx):
    if not _local(ctx):
        return None
    if ctx.read_json(limit=4096) != {}:
        return ctx.fail(400, "选择文件无需额外参数")
    if os.name != "nt":
        return ctx.fail(501, "请填写 .enl 文件的完整路径")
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
$dialog = [Windows.Forms.OpenFileDialog]::new()
$dialog.Title = 'EndNote (.enl)'
$dialog.Filter = 'EndNote library (*.enl)|*.enl'
$dialog.RestoreDirectory = $true
$timer = [Windows.Forms.Timer]::new()
$timer.Interval = 50
$timer.add_Tick({ if ([EndNotePickerWindow]::Raise($owner.Handle)) { $timer.Stop() } })
try {
    $owner.Show()
    $timer.Start()
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) { $dialog.FileName }
} finally { $timer.Dispose(); $dialog.Dispose(); $owner.Dispose() }
"""
    try:
        completed = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-Command", script],
                                   capture_output=True, check=True, timeout=120,
                                   encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ctx.fail(500, "无法打开文件选择窗口，请填写 .enl 文件的完整路径")
    return ctx.json(200, {"ok": True, "path": completed.stdout.strip()})
