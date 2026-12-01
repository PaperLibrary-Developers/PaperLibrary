# Nexus × EndNote 验收清单

验收分支为 `endnote`。建议使用 Windows 版 EndNote 2025 和一份测试库，另备一篇只导入 Nexus 的 PDF。Word 插引留到后续版本。

## 准备测试环境

把 `C:\Users\Public\Documents\EndNote\Examples\Sample_Library_2025.enlx` 复制到本地测试目录，再在 EndNote 打开副本。EndNote 会创建同名的 `.enl` 和 `.Data`。也可以在 EndNote 新建测试库，创建「催化」和「基金」两个分组，把同一条有 PDF 的题录放入两组，再加入一条只有 DOI 的题录。

如果要用隔离的 Nexus 数据目录，在仓库根目录的 PowerShell 中执行以下命令，再打开本机浏览器的 `http://127.0.0.1:46129`。

```powershell
$nexusEndNoteTestData = Join-Path $env:TEMP ('nexus-endnote-acceptance-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $nexusEndNoteTestData | Out-Null
'{}' | Set-Content -LiteralPath (Join-Path $nexusEndNoteTestData '.seeded')
$env:PAPERLIB_SKIP_MIGRATE = '1'
python -m paperlib --port 46129 --data-dir $nexusEndNoteTestData --no-open --idle-exit 0
```

## 逐项验收

| 勾选 | 改动 | 操作 | 预期结果 |
|---|---|---|---|
| ☐ | 连接 EndNote 库 | 侧栏 `EndNote → 管理 → 连接 EndNote 库`。点 `浏览…` 选测试库的 `.enl`，也可以直接粘贴完整路径，再点 `连接`。 | 设置显示「已连接」。侧栏出现库名和分组集，可展开进入分组。 |
| ☐ | 分组与共用题录 | 分别进入含同一篇文献的两个分组，从各自列表打开该文献。另打开仅有 DOI 的条目。 | 两个分组的同一篇文献打开相同的详情地址。仅有 DOI 的题录可查看，并提示尚未附上 PDF。 |
| ☐ | 自动同步 | 保持 Nexus 运行。在 EndNote 新建一条题录并附上 PDF，再新建或改名一个分组，将该条放进去。等待约 20 秒。 | Nexus 自动出现更新后的分组和文献，PDF 可以打开。`立即同步` 可以主动刷新。 |
| ☐ | 共享原文 | 未开启本地副本时，从两边打开上述 PDF。检查 EndNote 的附件路径和 Nexus 原文目录。 | Nexus 能读到来自 EndNote 的 PDF，Nexus 原文目录中没有为这篇文献增加副本。 |
| ☐ | 库外附件与缺失 | 在测试库中用绝对路径关联一个 PDF。同步并打开它，再从磁盘移走这个测试附件。 | 库外 PDF 可以打开。路径不可用后，重新打开详情能看到文件缺失提示，卡片和笔记仍可查看。 |
| ☐ | 按分组保存副本 | 在连接管理中展开 `分组本地副本`，勾选两个含同一篇文献的分组。再在其中一组添加一篇新的有 PDF 文献。 | Nexus 在 `data\article\papers\EndNote 副本\` 保存已有和新增 PDF。同一份 PDF 由两个分组共用。 |
| ☐ | 断开和副本回退 | 点 `断开`。更新 EndNote 分组，并暂时移走测试库原文。打开 Nexus 已保存副本的卡片。 | 同步停止，侧栏标记「已断开」。副本仍可打开，项目和笔记仍在。 |
| ☐ | 重连、定位和换库 | 恢复测试附件，点 `重新连接`。关闭 EndNote 后将成对的测试 `.enl` 与 `.Data` 移到新目录，点 `重新定位`。再用 `连接 EndNote 库` 加入一个独立测试库。 | 原库续接之前的卡片、项目和笔记。第二个库单独列出，同名分组各归所属库。 |
| ☐ | 混合来源项目 | 点击侧栏 `项目 → ＋` 新建项目。打开一篇 Nexus 本地文献和一篇 EndNote 文献，分别点 `加入项目`。也可用文献列表的批量操作。 | 两篇在同一项目里出现。一张卡片可加入多个项目。在项目内从 `在此列表中检索` 搜索时，结果限定在当前项目。 |
| ☐ | 阅读笔记和关系图 | 在详情页写一条 `读书笔记` 并保存。在 EndNote 给该题录补写 `Research Notes`，同步后重开详情。在项目页打开 `文献关系图`。 | Nexus 笔记可编辑，EndNote 来源笔记单独显示。关系图按标签分支，能点回题录、PDF 和已保存的读书笔记。 |
| ☐ | 重启和本地文献回归 | 重启 Nexus，检查已连接库、分组副本选项、项目及笔记。再将一份独立本地 PDF 放进 `data\article\papers\` 的子目录，使用设置中的 `重新扫描`。 | 连接、选项和项目数据可恢复。独立本地 PDF 仍按真实目录原位登记。 |

当前实测范围为 Windows 上的 EndNote 2025 样例和隔离测试库。首版按每条题录的首个 PDF 关联阅读和保存副本。桌面窗口退出后，验收使用无头浏览器及后台测试。运行中的 EndNote 图形界面新增题录和挂载附件，以及 Windows 原生文件选择器，可按上表复验。
