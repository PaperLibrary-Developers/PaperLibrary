"""更新相关端点（阶段 2B：下载/状态/应用；阶段 1 的只读检查保留）。"""
from __future__ import annotations

from paperlib.update import check as check_mod
from paperlib.update import fetch as fetch_mod
from paperlib.update import service as service_mod
from paperlib.version import VersionError


def check(ctx):
    """GET /api/update/check：只检查，不下载。

    契约：200 {ok, available, reason, current, latest, checkedAt, message?}；
    502 {ok:false, code: timeout|network|no-manifest|invalid-manifest|signature|
    manifest-too-large|redirect-host|bad-url, error}；
    500 {ok:false, error}（本地 version.json 损坏）。
    """
    try:
        result = ctx.services.update.check()
    except fetch_mod.FetchError as exc:
        return ctx.fail(502, exc.message, {"code": exc.code})
    except check_mod.CheckError as exc:
        return ctx.fail(502, exc.message, {"code": exc.code})
    except VersionError as exc:
        return ctx.fail(500, "读取当前版本失败：" + str(exc))
    ctx.json(200, result)


def apply(ctx):
    """POST /api/update/apply：确认 staging 完整后写 data/updates/apply.json（幂等）。

    契约：200 {ok, applied, idempotent, apply:{schema,version,tag,fromVersion,fromTag,
    stagingPath,stagingRel,backupPath,backupRel,packageSha256,manifestSha256,files,bytes,createdAt}}；
    409 {ok:false, code:"staging-missing"|"staging-incomplete"|"version-mismatch"|
    "version-same"|"downgrade"|"busy", error}；
    500（本地 version.json 损坏）。
    """
    try:
        result = ctx.services.update.apply()
    except service_mod.UpdateServiceError as exc:
        return ctx.fail(exc.status, exc.message, {"code": exc.code})
    except VersionError as exc:
        return ctx.fail(500, "读取当前版本失败：" + str(exc))
    ctx.json(200, result)


def notes(ctx):
    """GET /api/update/notes：各版更新说明（公告正文），只读、失败自动降级。

    契约：200 {ok, source, fetchedAt, current, history}。
    source: github（刚拉到）/ cache（TTL 内缓存）/ stale-cache（拉取失败，用旧缓存）/
    none（从未成功且本地无缓存，前端回退内置 public/notice.json）。
    current 与 history[i] 形状：{id, tag, version, title, badge, date, publishedAt, url, body, bullets}。
    """
    ctx.json(200, ctx.services.update.notes())


def status(ctx):
    """GET /api/update/status：只读当前下载/校验/staging 状态（不会启动任务）。

    契约：200 {ok, phase, running, version, progress:{downloadedBytes,totalBytes,percent},
    ready, stagingVersion, stagingPath, error, code, updatedAt, lastCheckAt}。
    phase: idle/checking/downloading/verifying/extracting/ready/failed/cancelled。
    """
    ctx.json(200, ctx.services.update.snapshot())


def download(ctx):
    """POST /api/update/download：启动下载/续传，或取消当前下载。

    请求体可选 @{"cancel": true}@：取消当前任务（方案 B：取消即删，不保留残包）。
    契约：200 {ok, started, phase, running, version, progress, ready, stagingVersion,
    stagingPath, error, code, updatedAt, lastCheckAt}；
    400 {ok:false, code:"no-update"/..., error}（已是最新/无需下载）；
    502 {ok:false, code, error}（清单网络/签名/清单无效）；500（本地 version.json 损坏）。
    """
    try:
        body = ctx.read_json() or {}
    except ValueError:
        return ctx.fail(400, "请求体不是合法 JSON")
    if isinstance(body, dict) and body.get("cancel"):
        snapshot = ctx.services.update.cancel_download()
        return ctx.json(200, snapshot)
    try:
        snapshot = ctx.services.update.start_download()
    except service_mod.UpdateServiceError as exc:
        return ctx.fail(exc.status, exc.message, {"code": exc.code})
    except fetch_mod.FetchError as exc:
        return ctx.fail(502, exc.message, {"code": exc.code})
    except check_mod.CheckError as exc:
        return ctx.fail(502, exc.message, {"code": exc.code})
    except VersionError as exc:
        return ctx.fail(500, "读取当前版本失败：" + str(exc))
    ctx.json(200, snapshot)
