# 开屏公告改读 GitHub Release（2026-11-29 验收）

## 改了什么

开屏公告不再依赖手写正文：客户端通过 `GET /api/update/notes` 读取仓库 `releases.atom`，把每个 Release 正文解析成公告条目（标题 / 日期 / 要点），弹窗可 `‹ ›` 翻看历史版本。`public/notice.json` 从此只保留运营位（`promo` / `action` / `image`）、总开关与断网兜底。

- 解析与缓存：`paperlib/update/notes.py`（按 tag 累积到 `data/notice-cache.json`，TTL 6 小时；失败 30 分钟退避）
- 端点：`paperlib/api/update.py` + `paperlib/routes.py`（只读，永不 5xx）
- 前端：`public/js/notice.mjs`（`fetchReleaseNotes` / `noticeFromRelease` / `fetchNotice` + 翻页）、`public/js/views/settings.mjs`（「回看更新公告」）

## 验收（无头 Edge，临时库，560×820 与 390×844）

| 场景 | 结果 | 截图 |
|---|---|---|
| 首页自动弹出 | v2.0.1；徽标「版本更新 · v2.0.1」；版本条「v2.0.1 · 最新」；要点取自 Release 正文 | [01-notice-latest.png](01-notice-latest.png) |
| 点 `‹` 翻到上一版 | v2.0；徽标「重大更新 · v2.0」；历史版本不显示广告位 | [02-notice-prev.png](02-notice-prev.png) |
| 再翻一版 | v1.9.1 Nexus | [03-notice-prev2.png](03-notice-prev2.png) |
| 设置 → 关于 → 回看更新公告 | 同样打开 v2.0.1，保留「不再提示」勾选态 | [05-notice-from-settings.png](05-notice-from-settings.png) |
| 窄屏 390×844 | 头部单行（徽标 / 日期 / `‹ ›` / 关闭） | [06-notice-390.png](06-notice-390.png) |
| 夜间主题 | 徽标、列表、广告位配色正常 | [07-notice-night.png](07-notice-night.png) |

## 复现

    $env:PAPERLIB_SKIP_MIGRATE='1'
    python -m paperlib --host 127.0.0.1 --port 8791 --no-open --idle-exit 0 --data-dir <临时库>
    # 另开：msedge --headless=new --remote-debugging-port=9235 --user-data-dir=<临时 profile> http://127.0.0.1:8791/#/
    node tmp/notice-shots.mjs --port 9235 --out tmp/notice-shots

自动化回归：`python -X utf8 -B -m unittest test.test_notice_notes test.test_notice`、`node --test test/js/notice.test.mjs`、`python -X utf8 -B tools/contract_check.py`。
