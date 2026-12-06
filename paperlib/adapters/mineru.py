"""MinerU 版面解析服务（云端 Standard API，v4）。

配置存 data/mineru.json；token 用 DPAPI 加密，前端只看到 keyHint（不回显明文）。

解析流程（与官方文档一致）：
    POST /file-urls/batch                    申请上传地址（返回 batch_id + file_urls）
    PUT  file_urls[0]                        上传 PDF 字节
    GET  /extract-results/batch/{batch_id}   轮询（state: pending / running / done / failed）
    GET  full_zip_url                        下载 zip（layout.json / content_list.json / full.md）

免费额度约 1000 页/天（以 mineru.net 官网为准）；PDF 会上传到官方服务，
因此默认只在用户显式配置 token 后才启用，失败时由调用方降级到本地 PyMuPDF。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from paperlib.adapters.secret_store import dump_with_protected_secret, load_secret_field
from paperlib.util import read_json, write_json_atomic

BASE = "https://mineru.net/api/v4"
POLL_INTERVAL = 3.0
HTTP_TIMEOUT = 60

_QUERY = re.compile(r"\?[^\s'\"]*")


def _redact(text):
    """报错文案里不要把预签名地址的查询串（带签名）原样带出去。"""
    return _QUERY.sub("?[参数已隐藏]", str(text))


def _no_window():
    """打包成窗口程序后，别让每一次 curl 都闪一个黑框。"""
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    return {"creationflags": flag} if flag else {}


DEFAULTS = {
    "enabled": True,
    "apiKey": "",
    "modelVersion": "pipeline",
    "language": "en",
    "isOcr": False,
    "enableTable": True,
}


class MinerUError(RuntimeError):
    """调用 MinerU 失败（网络 / 配额 / 业务码）。"""


class MinerU:
    def __init__(self, data_dir):
        self.dir = Path(data_dir)
        self.file = self.dir / "mineru.json"
        self.settings = dict(DEFAULTS)
        self._lock = threading.RLock()
        self.load()

    # ---------------- 配置 ----------------

    def load(self):
        raw = read_json(self.file, {})
        self.settings = dict(DEFAULTS)
        if isinstance(raw, dict):
            self.settings.update(raw)
        if load_secret_field(self.settings, "apiKey") and self.file.is_file():
            try:
                self.save()
            except OSError:
                pass
        return self.settings

    def save(self):
        write_json_atomic(self.file, dump_with_protected_secret(self.settings, "apiKey"))

    def update(self, patch):
        patch = patch or {}
        with self._lock:
            return self._update_locked(patch)

    def _update_locked(self, patch):
        for key in ("enabled", "isOcr", "enableTable"):
            if patch.get(key) is not None:
                self.settings[key] = bool(patch.get(key))
        for key in ("modelVersion", "language", "apiKey"):
            value = patch.get(key)
            if value is None:
                continue
            text = str(value).strip()
            # 前端回传的是打码后的 keyHint（`xxxxx…abcd`）：当成密钥存下来，
            # 下次就真的拿着这串省略号去调 MinerU 了。打码值一律忽略。
            if key == "apiKey" and "…" in text:
                continue
            self.settings[key] = text
        self.save()
        return self.settings

    def key(self):
        env = str(os.environ.get("MINERU_TOKEN") or "").strip()
        return env or str(self.settings.get("apiKey") or "").strip()

    def ready(self):
        return len(self.key()) > 8

    def public_settings(self):
        key = self.key()
        return {
            "enabled": bool(self.settings.get("enabled")),
            "hasKey": self.ready(),
            # 短 key 前后一截会拼出整串，只留尾部四位。
            "keyHint": (("…" + key[-4:]) if len(key) <= 12 else (key[:5] + "…" + key[-4:])) if key else "",
            "fromEnv": bool(str(os.environ.get("MINERU_TOKEN") or "").strip()),
            "modelVersion": self.settings.get("modelVersion"),
            "language": self.settings.get("language"),
            "isOcr": bool(self.settings.get("isOcr")),
            "enableTable": bool(self.settings.get("enableTable")),
            "signupUrl": "https://mineru.net",
            "note": ("已配置 MinerU token：解析时 PDF 会上传到 mineru.net（免费额度约 1000 页/天）"
                     if self.ready() else
                     "未配置 token：翻译会改用本地 PyMuPDF 提取版面，图注与参考文献分不开，成品观感下降"),
        }

    # ---------------- 客户端 ----------------

    def _headers(self):
        token = self.key()
        if not token:
            raise MinerUError("未配置 MinerU API Key（设置 → API 服务 → MinerU API）")
        return {"Authorization": "Bearer " + token, "Content-Type": "application/json"}

    def _request(self, method, path, body=None):
        url = BASE + path
        data = None
        headers = self._headers()
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except Exception as exc:  # noqa: BLE001 - 统一转 MinerUError
            raise MinerUError("请求 MinerU 失败：%s" % _redact(exc)) from exc
        try:
            payload = json.loads(raw)
        except ValueError as exc:
            raise MinerUError("MinerU 返回的不是 JSON：%s" % raw[:200]) from exc
        code = payload.get("code")
        if code not in (0, "0", None):
            raise MinerUError("MinerU 业务错误 %s：%s" % (code, payload.get("msg") or payload.get("message") or ""))
        return payload.get("data") or {}

    def parse_options(self):
        """Effective wire options shared by the cache and the upload request."""
        settings = dict(self.settings)
        return {
            "model_version": settings.get("modelVersion") or "pipeline",
            "language": settings.get("language") or "en",
            "is_ocr": bool(settings.get("isOcr")),
            "enable_table": bool(settings.get("enableTable")),
        }

    @staticmethod
    def parse_fingerprint(source_hash, options):
        # File names, correlation IDs and credentials don't change PDF parsing.
        identity = {"pdf": source_hash, "api": BASE, "options": options}
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()

    def submit(self, pdf_path, data_id="", *, options=None):
        """申请上传地址；返回 (batch_id, upload_url)。"""
        name = Path(pdf_path).name
        body = {
            "files": [{"name": name, "data_id": data_id or name}],
            **(self.parse_options() if options is None else options),
        }
        data = self._request("POST", "/file-urls/batch", body)
        batch_id = str(data.get("batch_id") or "")
        urls = data.get("file_urls") or []
        if not batch_id or not urls:
            raise MinerUError("MinerU 没有返回 batch_id / 上传地址")
        return batch_id, urls[0]

    def upload(self, upload_url, pdf_path):
        """PUT 上传 PDF。curl 优先（urllib 对 OSS 预签名地址容易 SSL EOF），失败再回退 urllib。"""
        curl = "curl.exe" if os.name == "nt" else "curl"
        command = [curl, "-sS", "-o", os.devnull, "-w", "%{http_code}",
                   "-T", str(pdf_path), upload_url]
        detail = ""
        try:
            proc = subprocess.run(command, capture_output=True, timeout=300, **_no_window())
            if proc.returncode == 6:  # 主机名解析失败，尚未发送 PDF。
                time.sleep(1)
                proc = subprocess.run(command, capture_output=True, timeout=300, **_no_window())
            if proc.returncode:
                # curl 自身出错（代理/证书/网络栈）：换 urllib 再试，别把整单判死
                detail = _redact(proc.stderr.decode("utf-8", "replace").replace(upload_url, "[上传地址]"))
                print("[mineru] curl 上传失败，改用 urllib 重试：%s" % detail[:200])
            else:
                status = proc.stdout.decode("ascii", "replace").strip()
                if status.isdecimal() and 200 <= int(status) < 300:
                    return True
                raise MinerUError("OSS 上传失败（HTTP %s）" % status)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            detail = detail or str(exc)
        # 兜底：urllib
        try:
            body = Path(pdf_path).read_bytes()
            req = urllib.request.Request(upload_url, data=body, method="PUT")
            with urllib.request.urlopen(req, timeout=300) as resp:
                if 200 <= resp.status < 300:
                    return True
                raise MinerUError("OSS 上传失败（HTTP %s）" % resp.status)
        except MinerUError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MinerUError("上传 PDF 失败：%s" % _redact(detail or exc)) from exc

    def poll(self, batch_id):
        data = self._request("GET", "/extract-results/batch/" + batch_id)
        items = data.get("extract_result") or []
        return items[0] if items else {}

    def wait(self, batch_id, *, timeout=900, on_progress=None, should_cancel=None):
        deadline = time.time() + timeout
        glitches = 0
        while True:
            if should_cancel and should_cancel():
                raise MinerUError("任务已取消")
            try:
                item = self.poll(batch_id)
                glitches = 0
            except MinerUError as exc:
                # 十几分钟的解析里偶尔一次网络抖动不该让整单失败
                glitches += 1
                if glitches >= 3 or time.time() > deadline:
                    raise
                print("[mineru] 轮询暂时失败，稍后重试：%s" % _redact(exc))
                time.sleep(POLL_INTERVAL)
                continue
            state = str(item.get("state") or "")
            if on_progress:
                on_progress(state, item)
            if state == "done":
                return item
            if state == "failed":
                raise MinerUError("MinerU 解析失败：%s" % (item.get("err_msg") or "未知原因"))
            if time.time() > deadline:
                raise MinerUError("MinerU 解析超时（%d 秒）" % timeout)
            time.sleep(POLL_INTERVAL)

    def download(self, url, dest):
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            with urllib.request.urlopen(url, timeout=300) as resp:
                dest.write_bytes(resp.read())
        except Exception as exc:  # noqa: BLE001
            raise MinerUError("下载解析结果失败：%s" % _redact(exc)) from exc
        return dest
