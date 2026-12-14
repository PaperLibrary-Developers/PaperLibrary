"""Render the Windows checks in the GitHub Actions job summary."""
from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
STATUS = {
    "success": "✅ 通过", "failure": "❌ 失败", "skipped": "⏭️ 跳过", "cancelled": "⏹️ 已取消",
}
CHECKS = (
    ("static", "静态检查", "Ruff、Python AST 与前端模块导入"),
    ("package", "发行 ZIP", "回归测试、API 契约、WebView2 首页启动"),
    ("installer", "Windows 安装器", "安装、迁移文献库、卸载与重装保留数据"),
    ("update_restart", "原生更新", "应用新版、重启并保留 SQLite 与 PDF"),
    ("update_rollback", "原生回滚", "新版健康检查失败后恢复旧版与数据"),
)
CI_CHECKS = (
    CHECKS[0],
    ("source", "源码回归", "暂存源码检查、Python、Node 和 API 契约"),
    ("build", "构建 ZIP", "便携 Python、发行包和 SHA-256"),
    ("package", "发行 ZIP", "解包后 API 契约、WebView2 首页启动"),
    *CHECKS[2:],
)
PACKAGE_STAGES = {
    "Build and verify portable Python": "内置 Python 与运行库",
    "Staged source checks": "暂存源码检查",
    "Python regression tests": "Python 回归测试",
    "Node regression tests": "Node 回归测试",
    "API contracts in staged source": "源码 API 契约",
    "Build release ZIP": "构建发行 ZIP",
    "API contracts in extracted release ZIP": "解包后 API 契约",
    "Native WebView2 launch from extracted ZIP": "解包后 WebView2 启动",
}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def metrics(run: Path) -> dict[str, str]:
    details = {}
    python = read(run / "python-tests.log")
    if results := read(run / "python-results.json"):
        counts = json.loads(results)
        details["Python regression tests"] = (
            f"{counts['tests']} 项运行 · {counts['failed']} 项失败 · {counts['skipped']} 项跳过"
        )
    elif completed := re.search(r"(?m)^Ran (\d+) tests? in .+", python):
        result = re.search(r"(?m)^(?:OK|FAILED)(?: \(([^\n]*)\))?$", python)
        counts = dict(re.findall(r"\b([a-z]+(?: [a-z]+)*)=(\d+)", result[1] or "")) if result else {}
        failed = sum(int(counts.get(key, 0)) for key in ("failures", "errors", "unexpected successes"))
        details["Python regression tests"] = f"{completed[1]} 项运行 · {failed} 项失败 · {counts.get('skipped', 0)} 项跳过"
    node = dict(re.findall(r"(?m)^# (pass|fail|skipped|cancelled) (\d+)$", read(run / "node-tests.log")))
    if node.keys() >= {"pass", "fail", "skipped", "cancelled"}:
        details["Node regression tests"] = (
            f"{node['pass']} 项通过 · {node['fail']} 项失败 · {node['skipped']} 项跳过"
        )
        if node["cancelled"] != "0":
            details["Node regression tests"] += f" · {node['cancelled']} 项取消"
    for name, filename in (("API contracts in staged source", "contracts.json"),
                           ("API contracts in extracted release ZIP", "package-contracts.json")):
        if report := read(run / filename):
            counts = Counter(row["result"] for row in json.loads(report)["results"])
            details[name] = f"{counts['PASS']} 项通过 · {counts['FAIL']} 项失败 · {counts['SKIP']} 项跳过"
    return details


def collect(root):
    reports = list(root.glob("*/verification-stages.json"))
    if len(reports) != 1:
        return {}
    run = reports[0].parent
    return dict(stages=json.loads(read(reports[0])), stats=metrics(run),
                slowest=json.loads(read(run / "slow-tests.json") or "[]"))


def render(steps: dict, status: str, mode: str, version: str, commit: str, report_root: Path,
           release_notes: str = "", summaries=None) -> str:
    def outcome(step: str) -> str:
        return STATUS.get(steps.get(step, {}).get("outcome"), "— 未运行")

    channel = {"preview": "发布预演", "publish": "正式发布", "ci": "持续集成"}[mode]
    context = [channel, "Windows Server 2022 · x64"]
    if re.fullmatch(r"\d+\.\d+\.\d+", version):
        context.append(f"`v{version}`")
    if re.fullmatch(r"[0-9a-f]{40}", commit):
        context.append(f"`{commit[:7]}`")

    checklist = CI_CHECKS if mode == "ci" else CHECKS
    checks = sum(steps.get(step, {}).get("outcome") == "success" for step, *_ in checklist)
    if summaries is None:
        summaries = {"ZIP": collect(report_root)}
    stages, stats, slowest = [], {}, []
    for label, summary in summaries.items():
        stages.extend((label, row) for row in summary.get("stages", []))
        stats.update(summary.get("stats", {}))
        slowest.extend(summary.get("slowest", []))
    lines = ["# PaperLibrary · Windows 验收", "", "　•　".join(context), "",
             f"**{STATUS.get(status, '— 未知')}**　·　核心检查 **{checks}/{len(checklist)}** 通过", "",
             "| 检查 | 结果 | 验收内容 |", "| :--- | :---: | :--- |"]
    lines.extend(f"| {label} | {outcome(step)} | {scope} |" for step, label, scope in checklist)

    if mode != "ci":
        sign = "sign_preview" if mode == "preview" else "sign_release"
        label = "预演签名" if mode == "preview" else "正式签名"
        lines += ["", "### 发布产物", "", "| 环节 | 结果 |", "| :--- | :---: |",
                  f"| 准备版本 | {outcome('prepare_version')} |",
                  f"| 生成发布说明 | {outcome('release_notes')} |", f"| {label} | {outcome(sign)} |",
                  f"| 上传产物 | {outcome('release_artifact')} |"]
        if mode == "publish":
            lines.append(f"| 发布与匿名下载验证 | {outcome('publish')} |")
        url = steps.get("release_artifact", {}).get("outputs", {}).get("artifact-url", "")
        artifact = urlsplit(url)
        if artifact.scheme == "https" and artifact.netloc == "github.com" and not re.search(r"[\s<>()]", url):
            label = "下载预演产物" if mode == "preview" else "下载已验证的发行产物"
            lines += ["", f"[{label}]({url})"]

    if stages:
        detail = [f"**{label}** {stats[key]}" for key, label in (
            ("Python regression tests", "Python"), ("Node regression tests", "Node"),
            ("API contracts in extracted release ZIP", "ZIP 契约"),
        ) if key in stats]
        if detail:
            lines += ["", "### 测试结果", "", "<br>\n".join(detail)]
        lines += ["", "<details>", "<summary>查看验证明细与耗时</summary>", "",
                  "| 阶段 | 结果 | 用时 | 测试明细 |", "| :--- | :---: | ---: | :--- |"]
        for label, row in stages:
            name = row["name"]
            title = PACKAGE_STAGES[name]
            if mode == "ci" and name == "Build and verify portable Python":
                title += f"（{label}）"
            result = STATUS["success" if row["status"] == "Passed" else "failure"]
            lines.append(f"| {title} | {result} | {row['seconds']:g} 秒 | {stats.get(name, '—')} |")
        lines += ["", "</details>"]

    if slowest:
        lines += ["", "<details>", "<summary>最慢的 20 个 Python 用例</summary>", "",
                  "| 用时 | 用例 |", "| ---: | :--- |"]
        lines.extend(f"| {seconds:.2f} 秒 | `{name}` |" for seconds, name in slowest)
        lines += ["", "</details>"]

    if release_notes.strip():
        lines += ["", "---", "", release_notes.strip()]
    return "\n".join(lines) + "\n"


def main() -> None:
    root = Path(os.environ["RUNNER_TEMP"]) / "paperlibrary-check"
    if sys.argv[1:] == ["--export"]:
        report = collect(root)
        archive = collect(root.with_name("paperlibrary-archive"))
        if archive:
            report.setdefault("stages", []).extend(archive["stages"])
            report.setdefault("stats", {}).update(archive["stats"])
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
            print("report=" + json.dumps(report), file=out)
        return
    summaries = None
    if os.environ["CHECK_MODE"] == "ci":
        needs = json.loads(os.environ["CHECK_JOBS"])
        steps = {key: {"outcome": value} for job in needs.values()
                 for key, value in job["outputs"].items() if key in {row[0] for row in CI_CHECKS}}
        steps["build"] = {"outcome": needs["bundle"]["result"]}
        summaries = {label: json.loads(needs[name]["outputs"].get("report") or "{}")
                     for label, name in (("源码", "source"), ("ZIP", "bundle"))}
    else:
        steps = json.loads(os.environ["CHECK_STEPS"])
    release_dir = os.environ.get("RELEASE_DIR")
    version = os.environ.get("CHECK_VERSION", "")
    if not version and (version_file := read(ROOT / "version.json")):
        version = json.loads(version_file)["version"]
    notes = ""
    if release_dir and steps.get("release_notes", {}).get("outcome") == "success":
        notes = read(Path(release_dir) / "release-notes.md")
    report = render(
        steps, os.environ["CHECK_STATUS"], os.environ["CHECK_MODE"],
        version, os.environ.get("GITHUB_SHA", ""),
        root, notes, summaries,
    )
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        summary.write(report)
    print("Windows verification summary written.")


if __name__ == "__main__":
    main()
