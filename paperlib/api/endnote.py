"""Local EndNote connections and mixed-source project endpoints."""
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


def project(ctx):
    body = ctx.read_json() or {}
    if not isinstance(body, dict):
        return ctx.fail(400, "请求必须是对象")
    project_id = ctx.params.get("id")
    try:
        result = ctx.services.endnote.project(project_id, body.get("action") if project_id else "create",
                                              name=body.get("name"), ids=body.get("ids", []))
    except EndNoteReadError as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, "id": result, "projects": ctx.services.endnote.list()["projects"]})


def pick(ctx):
    if not _local(ctx):
        return None
    if ctx.read_json(limit=4096) != {}:
        return ctx.fail(400, "选择文件无需额外参数")
    if os.name != "nt":
        return ctx.fail(501, "请填写 .enl 文件的完整路径")
    script = """
Add-Type -AssemblyName System.Windows.Forms
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$owner = [Windows.Forms.Form]::new()
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$owner.Show()
$dialog = [Windows.Forms.OpenFileDialog]::new()
$dialog.Title = 'EndNote (.enl)'
$dialog.Filter = 'EndNote library (*.enl)|*.enl'
$dialog.RestoreDirectory = $true
try {
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) { $dialog.FileName }
} finally { $dialog.Dispose(); $owner.Dispose() }
"""
    try:
        completed = subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-Command", script],
                                   capture_output=True, check=True, timeout=120,
                                   encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ctx.fail(500, "无法打开文件选择窗口，请填写 .enl 文件的完整路径")
    return ctx.json(200, {"ok": True, "path": completed.stdout.strip()})
