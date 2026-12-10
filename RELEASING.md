# PaperLibrary 发布流程（方案一：GitHub Releases 整包替换）

> 适用：阶段 0 及其后的每次公开发布。更新机制（检查/下载/立即安装/回滚/自动下载）已落地。
> 本文与 `shared/contracts/update-manifest.md`（清单契约）、`version.json`（唯一版本来源）配套。

## 1. 仓库与稳定地址

- 规范仓库：`https://github.com/PaperLibrary-Developers/PaperLibrary`（公开）
- 旧地址 `yijiey53-svg/paper-library-app` 会 301 到上者；客户端与新发布一律使用规范地址。
- 客户端只访问稳定地址（**不调用 api.github.com**，避开匿名 60 次/小时限制）：

      https://github.com/PaperLibrary-Developers/PaperLibrary/releases/latest/download/update-manifest.json

- 资产下载实测重定向：`github.com`(301→规范名) → `github.com`(302) → `release-assets.githubusercontent.com`(200)。
  下载实现的允许主机列表至少包含 `github.com`、`release-assets.githubusercontent.com`（最终列表待复核）。

## 2. 资产命名规范

每个公开 Release **必须**包含：

| 资产 | 命名 | 说明 |
|---|---|---|
| 首选 Windows 安装器 | `PaperLibrary-Setup.exe` | Inno Setup 6，从同一个已校验的 ZIP 生成，每用户安装 |
| 完整包 | `PaperLibrary.<tag>.HELIX.zip`（如 `PaperLibrary.v2.0.HELIX.zip`） | 由 `tools/release.py` 构建 + `tools/package_zip.py` 打包；**不得包含 `data/`** |
| 更新清单 | `update-manifest.json` | schema=1，Ed25519 签名，见清单契约 |

可选：`SHA256SUMS`（一行一个 `<sha256>  <文件名>`）、`release-notes-<tag>.md`（更新说明）。

硬约束：

- 版本号只在 `version.json` 维护；`tag` 规则：patch=0 用 `v<major>.<minor>`（如 `v1.6`），
  patch>0 用完整 `v<major>.<minor>.<patch>`（如 `v1.7.1`），与 zip 名一致。
- zip 内不得有用户 `data/`、设置、API Key、本机路径；根目录必须有 `PaperLibrary.exe`（新包还要有 `version.json`）。
- 私钥（`%USERPROFILE%\.paperlibrary\update-signing-key.json` 或 CI secret）**绝不**上传或打进包。

### 2.1 更新公告与 Release 正文

开屏公告的正文（标题、日期、要点）**不需要手写**：客户端经 `GET /api/update/notes` 读取本仓库 `releases.atom`，把每个 Release 正文解析成公告条目。

- 发布时把 `--notes-file` 写清楚，公告内容随之生效；不必再改 `public/notice.json`。
- 正文结构建议（现有各版即此格式）：一级标题；紧跟一个基本信息无序列表（发布日期 / 版本 / 对比版本 / 系统要求）；`## 本次更新看点` 的有序列表——客户端取该节条目作为公告要点，其余小节只计入「共 N 项更新」。
- `public/notice.json` 只保留运营位（`promo` / `action` / `image`）、总开关 `enabled` 与断网兜底文案。
- atom 只返回最近 10 个 Release；客户端按 tag 累积到 `data/notice-cache.json`（TTL 6 小时），历史版本不会因窗口滑动而丢失。不调用 `api.github.com`，不消耗匿名额度。

## 3. 发布步骤（P0-06 起脚本化）

发布脚本：`tools/update_publish.py`。**默认只产出资产不发布**；真正发版必须显式 `--publish --yes`。

### 3.1 一条命令产出全部资产（不推送）

构建机需要 Inno Setup 6，可用 `winget install --id JRSoftware.InnoSetup --exact --scope user` 安装。脚本从 PATH 和常见安装目录寻找 ISCC，也可用 `ISCC` 环境变量指定编译器路径。

`--build` 和复用 `--zip` 均从该 ZIP 编译安装器，EXE 加入 SHA256SUMS 和发布记录。上传后会额外匿名下载 latest 安装器并比对本地大小和 SHA-256。更新清单仍只指向签名校验的便携 ZIP，兼容旧客户端。EXE 的 Windows Authenticode 签名需单独配置，当前流程不会签署 EXE。

只构建安装器可运行 `python tools/build_installer.py --zip <本版本完整包> --min-windows 10.0.17763 --out dist`。只在本地验证便携产物时可给 update_publish.py 加 `--portable-only`。首次发布安装版前参照 installer/README.md 实测旧库导入、更新和卸载。


     python tools/update_publish.py --build --min-windows <x.y.z>

依次执行：全量测试 → `tools/release.py` 构建 → `tools/package_zip.py` 打包 →
计算 zip 大小/SHA-256 → 生成并 Ed25519 签名 `update-manifest.json` → 写 `SHA256SUMS` 与
`release-<tag>.json` 记录 → 用 `tools/verify_release.py` 离线校验（清单结构+验签、资产大小/
SHA-256、zip 无 `data/`、含 `PaperLibrary.exe` 与匹配的 `version.json`）。

- 输出目录默认 `dist`（`--out` 可改）；`--zip <path>` 复用已有包；`--skip-tests` 仅紧急重跑用。
- `--min-windows` **必须显式给出**（或环境变量 `PAPERLIB_MIN_WINDOWS`）：它是最低 Windows
  版本的产品决定项（待确认），脚本不猜默认值。
- 任意一步失败即返回非 0，不会留下"看似成功"的发布。

### 3.2 改版本号

     python tools/update_publish.py --set-version 1.7.0

只改 `version.json`（version=1.7.0、tag=v1.7），**需要自己提交**；发布时脚本要求工作区干净、
`version.json` 已提交到 HEAD。

### 3.3 真正发版（推送 tag + 创建 Release + 发布后校验）

     python tools/update_publish.py --zip dist/PaperLibrary.v2.0.HELIX.zip \
         --min-windows <x.y.z> --publish --yes [--notes-file dist/release-notes-v1.6.md]

脚本会：校验工作区干净 → 拒绝本地/远端已存在的 tag → 创建并推送 `v<major>.<minor>` tag →
`gh release create` 上传 EXE + zip + `update-manifest.json` + `SHA256SUMS` + `release-<tag>.json` →
用稳定地址 + 真实下载做发布后校验。发布后校验失败会返回非 0（Release 已建，不回滚，需人工处理记录）。

### 3.4 手动等价步骤（脚本不可用时）

1. 确认 `version.json` 已更新并提交。
2. `python -m unittest discover -s test`；`python tools/release.py`；`python tools/package_zip.py --src <包>`。
3. `python tools/update_manifest.py sign --in <manifest.json> --out dist/update-manifest.json`。
4. 先用上节命令生成 EXE 并核对 SHA256SUMS，然后 `git tag v<tag>`；`git push origin v<tag>`；
   `gh release create v<tag> <zip> dist/update-manifest.json dist/PaperLibrary-Setup.exe dist/SHA256SUMS dist/release-<tag>.json --title "PaperLibrary v<tag> HELIX" --notes-file <说明>`。
5. `python tools/verify_release.py --manifest dist/update-manifest.json --latest --download --installer-path dist/PaperLibrary-Setup.exe`。

### 3.5 发布后校验（必须全绿才视为发布成功）

     python tools/verify_release.py --manifest dist/update-manifest.json --latest --download --installer-path dist/PaperLibrary-Setup.exe

## 4. 发布后校验项（tools/verify_release.py）

- 稳定地址 `latest/download/update-manifest.json` 可匿名访问；
- 清单结构符合 schema=1，Ed25519 验签通过（内置公钥）；
- 清单字节数与 `Content-Length`、实际下载字节数一致；
- 下载资产 SHA-256 与清单一致；
- zip 无顶层 `data/`、无绝对路径/上跳条目、含 `PaperLibrary.exe`、`version.json` 版本匹配；
- `--latest` 时线上清单与本地清单语义一致。

任一 FAIL 即判定发布失败；WARN 需人工确认（例如历史资产没有 version.json）。

## 5. 当前状态（2026-12-05）

- **v2.2 已发布**（2026-12-05，版本 `2.2.0`；tag `v2.2`（annotated `b8464d33`）→ **`4cf2f04`**，Liquid Glass 界面重做、EndNote 文献库接入、框选译文保存为旁注、批量选择与反馈入口）：
  - zip `PaperLibrary.v2.2.HELIX.zip` 59,525,288 字节，sha256 `233268814692efb07f459a9642b3edfb451b8c1e05cf98e684d7fe1ed02a3d55`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6、minWindows 10.0.17763）、`SHA256SUMS`、`release-v2.2.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）；
  - 发布前验证：Python 全量 **888 项 / 1 跳过 / 0 失败**；Node **69**；API 契约 **65 通过 / 0 失败 / 19 跳过（共 84）**；
    `tools/check_windows.ps1` 完整模式通过（1404 文件 / 115.5 MB → zip 56.8 MB，解包后包内解释器复跑契约 65 / 0 / 19）；
    打 tag 后 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版包含 v2.1.1 之后 **36 个提交**：34 个功能/修复（Liquid Glass 界面 15、EndNote 接入 9、框选译文与写回 3、列表/设置/反馈 7），
    外加契约登记 `e356979`（EndNote 6 个端点补进快照，78 → 84 行）与 v2.1.1 簿记。清单见 Release 正文与 `HANDOFF.md` §0。
  - **已知偶发**：全量首轮曾出现 `test_update_helper_health.test_single_success_is_not_enough` 偶发失败
    （`free_port()` 先取端口再交给 helper，全量并发时可能撞车，报 `rollback-failed`）；单独重跑与第二轮全量均通过。
    后续可给该用例加进程锁或端口占用重试。
  - 兼容性：新增 6 个 EndNote 端点；`prefs` 新增 `skin`（默认 `glass`）、主题默认 `paper`——**升级后默认界面为 Liquid Glass 浅色**，
    可在设置切「经典」；`library.db` 新增 meta 键 `endnote`，文献卡片新增可空 `endnote` 字段，旧库无需迁移。
- **v2.1.1 已发布**（2026-11-29，版本 `2.1.1`；tag `v2.1.1`（annotated `e5eea7d8`）→ **`437dd85`**，翻译并发上限放宽到 200、未配密钥的启动提示、跨栏图注与旧译文框选写回修复）：
  - zip `PaperLibrary.v2.1.1.HELIX.zip` 59,483,909 字节，sha256 `38f2fbcc78c44ebd56193cc0daa432e00410b37e8359f4311402c52f7931855e`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6、minWindows 10.0.17763）、`SHA256SUMS`、`release-v2.1.1.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）；
  - 发布前验证：Python 全量 **872 项 / 1 跳过 / 0 失败**；Node **65**；API 契约 **65 通过 / 0 失败 / 13 跳过（共 78）**；
    `tools/check_windows.ps1` 完整模式通过（1395 文件 / 115.4 MB → zip 56.7 MB，解包后包内解释器复跑契约 65 / 0 / 13）；
    打 tag 后 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版内容（v2.1 之后 3 个功能提交）：`ffe9dc46`（跨栏图注还原翻译、区域重译取回图注、旧译文框选写回兼容）、
    `585dafa3`（翻译并发上限 64→200，默认仍 64）、`a8ea2280`（启动时未配 API Key 的右上角提示 + `?panel=api-ai` 直达）。
  - 兼容性：无接口变化（契约仍 78 条）；翻译并发的**合法区间上限** 64→200，出厂默认值不变。
- **v2.1 已发布**（2026-11-29，版本 `2.1.0`；tag `v2.1`（annotated `597a7b84`）→ **`4b9e0226`**，PDF 原位翻译、框选重译与批注体系、AI/设置页重构、开屏公告改读 GitHub Release）：
  - zip `PaperLibrary.v2.1.HELIX.zip` 59,478,569 字节，sha256 `fa28b72728e8fb00e13f7ec41497e3dcdd30d969b23713abf8562e9202f509db`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6、minWindows 10.0.17763）、`SHA256SUMS`、`release-v2.1.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）；
  - 发布前验证：Python 全量 **870 项 / 1 跳过 / 0 失败**（跳过的 `test_migrate.RealSourcesTest` 需真实旧库环境变量）；
    Node **61**；API 契约 **65 通过 / 0 失败 / 13 跳过（共 78）**；`tools/check_windows.ps1` 完整模式通过（1394 文件 / 115.4 MB → zip 56.7 MB，
    解包后包内解释器复跑契约 65 / 0 / 13）；打 tag 后 `test_update_publish` **8 项全通过、0 跳过**。
  - 发布期事故（已修）：仓库 `runtime/portable` 仍是 v2.0.1 的旧运行时、缺 `fonttools`，`make_portable.py` 自检失败后重建（88.6 MB）才打包。
    `check_windows.ps1` 用的是自己重建的临时运行时，**不会暴露仓库 runtime 缺件**——打包后必须抽查 zip 内 `runtime/portable/site-packages/<新依赖>`。
  - 兼容性：新增 `GET /api/update/notes`（契约快照 78 行）；移除阅读器「反色」按钮及其偏好、H/E/N 快捷键；
    `data/` 向后兼容（译文新增 `article/TranslatedPDF/` 子目录）。
  - 本版包含 v2.0.1 之后 **54 个提交**，清单见 Release 正文与 `HANDOFF.md` §0。
- **v2.0.1 已发布**（2026-11-24，版本 `2.0.1`；tag `v2.0.1`（annotated `c96b6544`）→ **`a0608993`**，主页卡片紧凑化、桌面版打开原文目录的前台焦点修复、启动器消息通道统一）：
  - zip `PaperLibrary.v2.0.1.HELIX.zip` 46,562,512 字节，sha256 `0153569f610a3461d19d7eaa0c223e4e3d96dea6bb1397ff385bf0ec10cf1656`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6、minWindows 10.0.17763）、`SHA256SUMS`、`release-v2.0.1.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）；
  - 发布前验证：Python 全量 **782 项 / 1 跳过 / 0 失败**（跳过的 `test_migrate.RealSourcesTest` 需真实旧库环境变量，与发布逻辑无关）；
    Node **53**；API 契约 **64 通过 / 0 失败 / 12 跳过（共 76）**；`tools/check_windows.ps1` 完整模式通过（1024 文件 / 99.0 MB → zip 44.2 MB，解包后包内解释器复跑契约 64 / 0 / 12）；
  - 打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版内容：`99995acc`（主页无子文件夹卡片去掉「直接存放文献」文案，进入按钮并入名称行）、`d45f9b44`（该布局前端单测）、
    `bf8f8c7e`（桌面版打开原文目录改经启动器在 UI 线程调用资源管理器，修复前台焦点；新增 `webview-request.mjs` 统一请求/超时，
    收紧 requestId 与消息字段校验）；另有合并 `f2dd3a3f` 与 v2.0 簿记 `7ccf74a2`。
  - 兼容性：无 HTTP 端点变化（契约仍 76 条）；新增桌面版内部 WebView 消息 `paperlibrary:papers-directory.request/.result`；`data/` 结构不变。
- **v2.0 已发布**（2026-11-24，版本 `2.0.0`；tag `v2.0`（annotated `be9a37f7`）→ **`28c2b2d9`**，代号 Nexus→HELIX、主页文件夹卡片与子文件夹标签页、图表按图注自动提取与定位、开屏公告、DPAPI 密钥加密与 HTTP 防护、README 与使用文档重写）：
  - zip `PaperLibrary.v2.0.HELIX.zip` 46,560,320 字节，sha256 `53fdc5d77c6049d2eb7cbb0ceaabf0a82b5e46e0e9160db83a48190f8b8f84e6`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6、minWindows 10.0.17763）、`SHA256SUMS`、`release-v2.0.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 **782 项 / 2 跳过 / 0 失败**（仓库运行）、**782 项 / 3 跳过 / 0 失败**（仓库外重建便携运行时 Python 3.11.9，第 3 个 skip 是便携环境没有 `cryptography` 的交叉校验）；
    Node **50 项**；API 契约 **64 通过 / 0 失败 / 12 跳过（共 76）**；`tools/check_windows.ps1` 完整模式通过（打包 1023 文件 / 99.0 MB → zip 44.2 MB，解包后用包内解释器复跑契约 64 / 0 / 12）。
  - 打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版内容：`36dc0af8`（代号全量改 HELIX）、`24aa6a57`（版本号 2.0.0）、`3b6deb5a`（应用内使用文档更新）、
    `e52f5576`（README 重写 + 14 张无头浏览器截图 + 开屏公告）、`28c2b2d9`（README 去掉硬编码版本号）；
    另有 v1.9.1 tag 之后合入的 30 个提交（清单见 Release 正文）。
  - 兼容性：发布资产改名 `PaperLibrary.<tag>.HELIX.zip`。客户端按**签名清单里的 URL** 下载，v1.9.1 及更早版本仍能正常升级；
    无端点移除（契约仍 76 条）；`data/` 结构不变，可直接沿用。
  - 命名约束：历史资产与本文件的历史块保持旧代号 Nexus，不回溯改名——否则与线上真实资产名和 sha256 对不上。
- **v1.9.1 已发布**（tag `v1.9.1`（annotated `b8e948e4`）→ **`5bd167d6`**，全文检索漏匹配与分面计数不一致修复、移除逐篇全文查询、分面聚合提速、README 重写）：
  - zip `PaperLibrary.v1.9.1.Nexus.zip` 44,106,998 字节，sha256 `c524e2cd1af82632e076fad1a19a34c78f6a14f11b63e80db0cdebd0cf94d7b6`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.9.1.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 **753 项 / 1 跳过 / 0 失败**；Node **15 项**；API 契约 **64 通过 / 0 失败 / 12 跳过（共 76，与 v1.9 相同）**；
    `tools/check_windows.ps1` 完整模式通过（仓库外重建运行时 → 753 项 → Node → 契约 → 打包 1041 文件 / 42.1 MB → 解包后再跑契约 64/0/12）。
  - 打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版内容：`b29beb6c`（检索匹配与分面口径）、`a4fa66da`（去逐篇全文查询 + 增量索引）、`08befbc6`（分面直接聚合）、
    `bc9b2886` + `b2695d56`（README 重写为使用手册 + 去掉硬编码版本号，两者在 v1.9 tag 之后、本版之前已推送）。
  - 性能（配对基准，同机同便携 Python）：千条库分面中位数 55.1 ms → 5.1 ms，万条库 242.4 ms → 35.2 ms；
    `fulltext:` 查询列表/分面由 60 / 0 变为 1,000 / 1,000。
  - 已知：`tools/release.py` 的 `INCLUDE` 不含 `assets/`，包内 README 的 12 张截图不会被带上（包内 1041 文件里无 `assets/readme/`），
    GitHub 页面显示正常；若要随包分发需在 INCLUDE 增加 `assets`，属未做的后续事项。
- **v1.9 已发布**（版本 `1.9.0`；tag `v1.9`（annotated `b36d270f`）→ **`4d0a5f73`**，设置页四栏折叠重构、分类目录与磁盘同步 + 递归扫描入库、PDF 补充材料标签页与批注、修复安装成功后仍提示立即安装）：
  - zip `PaperLibrary.v1.9.Nexus.zip` 44,098,077 字节，sha256 `154daab20741338a4363099da94fd86c7ce30b9bb2939cf95c44a3e48cc0c1dc`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.9.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 **744 项 / 1 跳过 / 0 失败**；Node **15 项**；API 契约 **64 通过 / 0 失败 / 12 跳过（共 76）**；
    `tools/check_windows.ps1` 完整模式通过（仓库外重建运行时 → 744 项 → Node → 契约 → 打包 1041 文件 / 42.1 MB → 解包后再跑契约 64/0/12）。
  - 打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**。
  - 版本命名：`1.9.0` 的 patch=0，按 `paperlib/version.py` 规则 tag 用两段 **`v1.9`**（与 v1.8.0→`v1.8` 一致）；
    客户端比较 `version` 字段（1.9.0），包名为 `PaperLibrary.v1.9.Nexus.zip`，三处一致（`version.json` / tag / 清单）。
  - 本版内容：`909ec77d` + `45d14227`（设置页四栏折叠与细化，下线 `POST /api/release/build`、导入上限固定 200）、
    `3232c082`（分类树读真实目录、递归扫描、内容指纹恢复关联）、`39141935`（安装成功后回收同版本下载缓存）、
    `760e44c1`（PDF 补充材料标签页与逐份批注）。
  - 兼容性：移除 `POST /api/release/build`（外部脚本调用 404）；契约快照 74→76 条；导入单批上限 20→200。
- **v1.8.5 已发布**（tag `v1.8.5`（annotated `42af375a`）→ **`ca9bba35`**，扩展补充材料抽取格式 + 修复更新成功后重复弹窗）：
  - zip `PaperLibrary.v1.8.5.Nexus.zip` 44,091,018 字节，sha256 `2e0fd717d6f6c56aefae8c45f0f6495654a13a569c571a3702bfb9e20549708c`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.5.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 **738 项 / 1 跳过 / 0 失败**；Node **15 项**；API 契约 **61 通过 / 0 失败 / 13 跳过**；
    `tools/check_windows.ps1` 完整模式通过（仓库外重建运行时 → 738 项 → Node → 契约 → 打包 1040 文件 / 42.0 MB → 解包后再跑契约 61/0/13）。
  - 打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**。
  - 本版内容：`ec8cebe9`（DOCX/DOC/RTF/XLSX 抽取、编码回退、旧附件补抽）+ `daafeb38`（成功状态不再弹窗，失败/回滚提示保留）。
  - 推送注意：GitHub 开启了邮箱隐私保护（GH007），两个待推送提交改写为 noreply 邮箱后推送，本地仓库 `user.email` 现为
    `340846053+Whisssssss@users.noreply.github.com`；提交内容未变，hash 由 `a64cb509`/`0186bb76` 变为 `ec8cebe9`/`daafeb38`。
- **v1.8.4 已发布**（tag `v1.8.4`（annotated `4dedec0a`）→ **`853eaa17`**，文献总结与问答改为一次发送全文、默认输出上限 128000）：
  - zip `PaperLibrary.v1.8.4.Nexus.zip` 43,498,053 字节，sha256 `9cc248a81274a44b65fae2604fe8c99f8ad4402fe28bcd2062d2f1173cbfa044`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.4.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 **733 项 / 1 跳过 / 0 失败**；Node **15 项**；API 契约 **61 通过 / 0 失败 / 13 跳过**；
    `tools/check_windows.ps1` 完整模式通过（仓库外重建运行时 → 733 项 → Node → 契约 → 打包 763 文件 → 解包后再跑契约 61/0/13）；
    打 tag 后复跑 `test_update_publish` **8 项全通过、0 跳过**（发布窗口期内该分支按设计跳过，不当作通过）。
  - 本版内容：`3a9446a4`（总结与问答共享全文前缀）+ `02f43a5c`（单次发送全文、移除分段提炼/缓存/复查、默认 `max_tokens` 128000）。
- **v1.8.3 已发布**（tag `v1.8.3`（annotated `e2761477`）→ **`488fe078`**，更新助手自动部署、安装失败后关窗、更新验证窗口 launchedPid 回填判定修复）：
  - zip `PaperLibrary.v1.8.3.Nexus.zip` 43,501,773 字节，sha256 `075a45c8b2d09bfa1ac6236442792137796025e402456c3b8473cddceb6afb9c`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.3.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、匿名下载、字节数与 SHA-256、zip 无 `data/`、含 `PaperLibrary.exe`）。
  - 发布前验证：Python 全量 737 项 / 0 失败（打 tag 前 2 项按设计/环境跳过；打 tag 后 `test_update_publish` **8 项全通过、0 跳过**）；
    `tools/check_windows.ps1` 完整模式（737 项 + Node 15 项 + API 契约 61/0/13，源码与解包各一次）；
    空版本更新验证 **27 项全通过**（同一提交只改版本号构建 v1.8.2/v1.8.3，本地 HTTPS 更新源 + 独立测试签名；34 字段一致、
    数据/程序备份存在、包外助手部署并升级到 1.8.3、整体缺失后自动补建、自动重开）。证据见 `tmp/noop-update-20261120/`。
  - 发布后补记：Windows CI 自加入工作流起一直是红的，原因是 `test_precheck_rejects_program_files` 把注入的
    Program Files 根写死成 `C:\`，而 GitHub Windows runner 的临时目录在 `D:\a\_temp`；已由 `b4fd2f3` 修复
    （按程序目录所在盘符注入根 + 反向对照），CI 现为绿（714 项 OK / 契约 61-0-13 ×2 / 打包解包通过）。
    该提交只改测试，不影响已发布资产。
- **v1.8.2 已发布**（tag v1.8.2 / Release 指向 `9367ed6`，大库装载与详情页生命周期优化 + 写入一致性/升级回滚修复）：
  - zip `PaperLibrary.v1.8.2.Nexus.zip` 43,498,137 字节，sha256 `d15f9f45f699fe85465d19bfa5ed9be784b0684ec61dca6e11886c7df02ade81`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.2.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、真实下载、SHA-256、zip 无 data/）。
  - 注意：发布前若已升级 `version.json` 但尚未打 tag，不要直接跑全量测试——旧版
    `test_update_publish` 会在该窗口真的执行发布；现已改为 tag 不存在时跳过并说明原因。
- **v1.8.1 已发布**（tag v1.8.1 / Release 指向 `9cd64b6`，修复更新检查 SSL 证书链校验失败）：
  - zip `PaperLibrary.v1.8.1.Nexus.zip` 43,371,547 字节，sha256 `331ef50245f9a4ba7b26f6469ca654bc5e2c364a4c9e68afc3c376e5986618cf`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.1.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（latest 清单一致、真实下载、SHA-256、zip 无 data/）。
- **v1.8.0 已发布**（tag v1.8 / Release 指向 `ca4c1f4`，完整更新机制 + 立即安装 + 自动下载开关）：
  - zip `PaperLibrary.v1.8.Nexus.zip` 43,370,712 字节，sha256 `6b147db1215134db28cc27f587cff921951d2ee3d86816d126065c892688de41`；
  - 资产：zip、`update-manifest.json`（keyId=e777a2f6）、`SHA256SUMS`、`release-v1.8.json`；
  - 发布后校验：9 PASS / 0 FAIL / 0 WARN（stable 清单一致、真实下载、SHA-256、zip 无 data/）。
- **v1.7.1 已发布**（tag/Release 指向 `c9aa3268`，含 P0-01~P0-06 与批量导入/AI 总结修复）：
  - zip `PaperLibrary.v1.7.1.Nexus.zip` 43,238,599 字节，sha256 `e844ba33ba07e44f…0f30032`；
  - 资产：zip、`update-manifest.json`（签名 keyId=e777a2f6）、`SHA256SUMS`、`release-v1.7.1.json`；
  - `latest/download/update-manifest.json` 匿名访问 200，清单 minWindows=`10.0.17763`；
  - 发布后校验：9 项通过 / 0 失败 / 0 警告（stable 清单一致、真实下载、SHA-256、zip 无 data/）。
- v1.6 的 Release 只保留 zip（无清单，历史资产）；新客户端从 v1.7.1 起走清单更新。
- 旧分支 `PaperLibrary`、`sci-lib-refactor/p0-safety-net` 与旧整理 tag 已按审计结论删除（R1）；
  GitHub 侧不可达对象缓存仍需 Support 清理，详见 `docs/update-p0-20261115/p0-05-audit.md`。
- 仓库已公开可见；私有数据（data/、settings、私钥）不在任何资产中。

## 6. GitHub Actions 手动一键发布

在仓库 Actions → **PaperLibrary manual release** → **Run workflow** 选择 main，
输入版本号（如 `2.2.1`）。首次建议不勾选 publish：执行完整 Windows 构建和
安装/重启/回滚验收，并将试跑产物与更新说明放在该次 Actions 的 Artifacts / Summary。
试跑使用临时测试签名密钥，**不推送 main、tag、Release，也不可将试跑清单用于正式更新**。

### 一次性配置

- 在 Settings → Environments 创建 `release`，部署分支限制为 main；可设置审批保护。
- 在该环境的 Secrets 添加 `PAPERLIB_UPDATE_SIGNING_KEY`，值必须为**现有签名私钥 JSON 的 seed 字段**（32 字节 seed 的 Base64），不可生成新的密钥替换。不要把私钥放入仓库、日志或聊天。
  已登录 GitHub CLI 的原 Windows 发布机可在 PowerShell 执行：

      (Get-Content "$env:USERPROFILE\.paperlibrary\update-signing-key.json" -Raw | ConvertFrom-Json).seed | gh secret set PAPERLIB_UPDATE_SIGNING_KEY --env release --repo PaperLibrary-Developers/PaperLibrary

  正式签名阶段会校验私钥是否对应客户端内置公钥；不符即停止。
- 可选：在 Settings → Secrets and variables → Actions → Repository secrets 添加
  `DEEPSEEK_API_KEY`。也可用环境 Secret 分别配置 release / release-preview。
  Repository variable `DEEPSEEK_MODEL` 默认为 `deepseek-flash`。接口为官方 HTTPS
  Chat Completions，只发送公开的 Git 提交标题与变更文件统计，不发送签名密钥、
  用户文献或本地数据。API 不可用则使用本地提交摘要；填写 notes 可覆盖自动说明。
  在 Actions 的 Summary 或生成说明步骤日志中查看 `Notes source`：`DeepSeek` 表示采用模型输出，
  `Manual` 表示采用手填内容，`Local fallback` 表示改用本地提交标题。括号仅记录固定诊断，
  例如 `missing_key`（当前环境未提供密钥）、`http_401`（认证失败）、`empty_content`（空内容）、
  `invalid_json` 或 `invalid_items`（未获得可用条目）。不会将这些诊断写进公开 Release 正文。
  空内容、网络中断、超时及 HTTP 408/429/500/502/503/504 最多重试一次；认证或输出校验失败不重试。
  回退仍可完成发版。仅需验证配置时请运行**预演**，不要为补说明重复发布相同版本。
- 正式发布需要仓库允许 Actions 的 GITHUB_TOKEN 写入 contents（包括 main 的版本号提交和 tag）。
  若 main 分支保护禁止此操作，流程会停止；不要为了绕过保护而关闭安全策略。

### 正式发布

试跑验收无误后，再次运行同一 workflow 并勾选 publish。流程重新验证确切的
版本提交、ZIP 和安装器（不是复用试跑的测试清单）；生成说明、签名、校验 SHA-256；
确保 main 在构建期间未变化、新 tag 未占用，然后提交版本号、推送 tag、创建 Release，
并匿名下载真实线上资产核验。重复版本、降版本、签名不匹配以及任何验收失败均停止。
若 tag/Release 已创建但后续网络校验失败，请核对仓库现场，不要盲目再次触发或覆盖 tag。
