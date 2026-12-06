# Nexus × EndNote 验收清单

建议使用 Windows 版 EndNote 2025 和一份测试库，另备一篇只导入 Nexus 的 PDF。Word 插引留到后续版本。

## 准备测试环境

把 `C:\Users\<username>\Documents\EndNote\Examples\Sample_Library_2025.enlx`（或 `%PUBLIC%\Documents\EndNote\Examples\Sample_Library_2025.enlx`）复制到本地测试目录，再在 EndNote 打开副本。EndNote 会创建同名的 `.enl` 和 `.Data`。也可以在 EndNote 新建测试库，创建「催化」和「基金」两个分组，把同一条有 PDF 的题录放入两组，再加入一条只有 DOI 的题录。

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
| ☐ | 按路径连接单库 | 打开侧栏 `EndNote → 管理`，粘贴测试库的 `.enl` 完整路径并按回车。 | 只连接指定的库。侧栏出现库名和分组集。 |
| ☐ | 扫描文件夹并去重 | 粘贴包含多个 `.enl` 的文件夹路径，点击 `连接`。再扫描一次只含已登记库的目录，以及一个空文件夹。 | 只扫描该文件夹当前层。独立的库分别显示，重复路径和相同库的备份会跳过。全部重复和没有找到时，右下角分别提示。 |
| ☐ | 批量浏览和拖入 | 点击内嵌导入栏的 `浏览…`，同时选中两个 `.enl`。在新版 Windows 桌面应用中，也可从资源管理器把 `.enl` 拖入导入栏。 | 每个选中或拖入的库按原路径登记，并读取同名 `.Data`。选择器打开时锁住页面，取消后可继续操作。 |
| ☐ | 分组与共用题录 | 分别进入含同一篇文献的两个分组，从各自列表打开该文献。另打开仅有 DOI 的条目。 | 两个分组的同一篇文献打开相同的详情地址。仅有 DOI 的题录可查看，并提示尚未附上 PDF。 |
| ☐ | 恢复已隐藏题录 | 如果连接管理显示隐藏数量，点击该库的 `恢复已隐藏题录`。 | 恢复源库中现存的隐藏题录及分组关系。此前保留的卡片、笔记和本地副本可继续使用。 |
| ☐ | 自动同步 | 保持 EndNote 和 Nexus 运行。在 EndNote 新建一条题录并附上 PDF，再新建或改名一个分组，将该条放进去。等待约 20 秒。 | Nexus 自动出现更新后的分组和文献，PDF 可以打开。`立即同步` 可以主动刷新。已有连接若处于断开状态，先点 `重新连接`。 |
| ☐ | 共享原文 | 从两边打开上述 PDF。检查 EndNote 的附件路径和 Nexus 原文目录。 | Nexus 直接读取 EndNote 的 PDF，Nexus 原文目录中没有为这篇文献增加副本。 |
| ☐ | 库外附件与缺失 | 在测试库中用绝对路径关联一个 PDF。同步并打开它，再从磁盘移走这个测试附件。 | 库外 PDF 可以打开。路径不可用后，重新打开详情能看到文件缺失提示，卡片和笔记仍可查看。 |
| ☐ | 断开与旧副本 | 点 `断开` 后更新 EndNote 分组。若该测试卡片在之前版本生成过副本，暂时移走测试库原文，再打开卡片。 | 同步停止，侧栏标记「已断开」。卡片和笔记仍可查看，已有副本仍可打开。 |
| ☐ | 重连、定位和换库 | 恢复测试附件，点 `重新连接`。关闭 EndNote 后将成对的测试 `.enl` 与 `.Data` 移到新目录，点 `重新定位`。再用内嵌导入栏加入一个独立测试库。 | 原库续接之前的卡片和笔记。第二个库单独列出，同名分组各归所属库。 |
| ☐ | 阅读笔记 | 在详情页写一条 `读书笔记` 并保存。在 EndNote 给该题录补写 `Research Notes`，同步后重开详情。 | Nexus 笔记可编辑，EndNote 来源笔记单独显示。 |
| ☐ | 重启和本地文献回归 | 重启 Nexus，检查已连接库和笔记。再将一份独立本地 PDF 放进 `data\article\papers\` 的子目录，使用设置中的 `重新扫描`。 | 连接和笔记恢复。独立本地 PDF 仍按真实目录原位登记。 |
| ☐ | 从 Nexus 建库并连接 | 在全部文献或文件夹中选择有 PDF 和无 PDF 的文献，点击 `新建 EndNote 库`。选择本地目录，输入带中文的库名。也从详情页单篇执行。 | 创建同名 `.enl` 和 `.Data`。有 PDF 的题录在 EndNote 内可以打开原文，无 PDF 的题录也会入库。Nexus 侧栏自动连接并按原卡片显示，保留笔记和所属文件夹。 |
| ☐ | 建库取消、文件缺失与同名保护 | 取消保存对话框。然后用已存在的 `.enl` 或同名 `.Data` 作为目标。最后将一篇已关联的测试 PDF 移走，用新库名再发送。 | 取消时没有新库。同名目标保留并提示改名。已移走 PDF 的题录仍入库，完成时报告缺失数量。 |
| ☐ | 导出题录与重复导入 | 点击 `导出 EndNote 题录`，在已有库选择 `EndNote Import`，并将 `Duplicates` 设为 `Discard Duplicates`。再用一份临时库验证已存在重复题录时同步。 | 已有题录不会再次入库。Nexus 会把同库中可确认的重复导入合并显示，并保留 PDF 和原卡片。 |

Windows 版 EndNote 2025 拒绝同时启动用于建库的后台实例。使用「新建 EndNote 库」前先退出 EndNote 桌面程序，Nexus 已连接的文献库仍可在侧栏查看。

当前版本按每条题录的首个 PDF 关联阅读。按分组保存副本已撤下，之前保存的 PDF 文件仍可作为已有卡片的备用原文。普通浏览器可粘贴路径或使用本机文件选择器，拖入原文件路径使用新版 Windows 桌面应用。

此前用验收库和 Nexus 旧连接的隔离副本复测。「预印本」恢复为 44 条，原有 14 张卡片的 ID 得以续接。EndNote 运行期间新建分组并加入已有题录后，Nexus 自动更新，两个分组指向同一张文献卡片。迁移库路径后成功重新定位，选错库作为定位目标会提示错误。
