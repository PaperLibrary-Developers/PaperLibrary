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
| ☐ | 恢复已隐藏题录 | 如果连接管理显示隐藏数量，点击该库的 `恢复已隐藏题录`。 | 恢复源库中现存的隐藏题录及分组关系。此前保留的卡片、笔记和本地副本可继续使用。 |
| ☐ | 自动同步 | 保持 EndNote 和 Nexus 运行。在 EndNote 新建一条题录并附上 PDF，再新建或改名一个分组，将该条放进去。等待约 20 秒。 | Nexus 自动出现更新后的分组和文献，PDF 可以打开。`立即同步` 可以主动刷新。已有连接若处于断开状态，先点 `重新连接`。 |
| ☐ | 共享原文 | 未开启本地副本时，从两边打开上述 PDF。检查 EndNote 的附件路径和 Nexus 原文目录。 | Nexus 能读到来自 EndNote 的 PDF，Nexus 原文目录中没有为这篇文献增加副本。 |
| ☐ | 库外附件与缺失 | 在测试库中用绝对路径关联一个 PDF。同步并打开它，再从磁盘移走这个测试附件。 | 库外 PDF 可以打开。路径不可用后，重新打开详情能看到文件缺失提示，卡片和笔记仍可查看。 |
| ☐ | 按分组保存副本 | 在连接管理中展开 `分组本地副本`，勾选两个含同一篇文献的分组。再在其中一组添加一篇新的有 PDF 文献。 | Nexus 在 `data\article\papers\EndNote 副本\` 保存已有和新增 PDF。同一份 PDF 由两个分组共用。 |
| ☐ | 断开和副本回退 | 点 `断开`。更新 EndNote 分组，并暂时移走测试库原文。打开 Nexus 已保存副本的卡片。 | 同步停止，侧栏标记「已断开」。副本和笔记仍可打开。 |
| ☐ | 重连、定位和换库 | 恢复测试附件，点 `重新连接`。关闭 EndNote 后将成对的测试 `.enl` 与 `.Data` 移到新目录，点 `重新定位`。再用 `连接 EndNote 库` 加入一个独立测试库。 | 原库续接之前的卡片和笔记。第二个库单独列出，同名分组各归所属库。 |
| ☐ | 阅读笔记 | 在详情页写一条 `读书笔记` 并保存。在 EndNote 给该题录补写 `Research Notes`，同步后重开详情。 | Nexus 笔记可编辑，EndNote 来源笔记单独显示。 |
| ☐ | 重启和本地文献回归 | 重启 Nexus，检查已连接库、分组副本选项及笔记。再将一份独立本地 PDF 放进 `data\article\papers\` 的子目录，使用设置中的 `重新扫描`。 | 连接和副本选项恢复。独立本地 PDF 仍按真实目录原位登记。 |

当前版本聚焦 EndNote 联动，项目栏已经撤下。首版按每条题录的首个 PDF 关联阅读和保存副本。分组中的题录数可能大于有 PDF 的条目数，副本数以存在且可读取的首个 PDF 为准。

本轮用验收库和 Nexus 旧连接的隔离副本复测。「预印本」恢复为 44 条，原有 14 张卡片的 ID 得以续接。38 份 PDF 副本逐一与原文核对 SHA-256。EndNote 运行期间新建分组并加入已有题录后，Nexus 自动更新，两个分组指向同一张文献卡片。迁移副本路径后成功重新定位，第二个库单独显示，选错库作为定位目标会提示错误。
