# Windows 安装器验收

使用本地普通 Windows 测试账号和 Inno Setup 6。测试会注册当前用户的卸载入口与开始菜单快捷方式，使用自动生成的临时 SQLite 库和示例 PDF。已有同名安装或开始菜单文件夹时会退出。无需联网或发布。

1. 运行 `python tools/release.py`，用 `python tools/package_zip.py --src <生成的目录> --out <新版本.zip>` 打包。
2. 运行 `python tools/build_installer.py --zip <新版本.zip> --out dist/installer --min-windows 10.0.17763`。
3. 运行 `python -X utf8 tools/accept_installer.py --new-setup dist/installer/PaperLibrary-Setup.exe --new-zip <新版本.zip>`，先验证损坏的旧库会阻止安装，而且能在同一位置重试，再验证导入正常旧库、开始菜单入口、卸载保留库和重新安装。Windows CI 同样会运行此检查。
4. 验证跨版本时追加 `--old-setup <旧安装器.exe>`。测试会从旧安装开始，调用包内真实更新助手备份与替换程序文件，再用更新后的内置 Python 读取原文献。下载、桌面重启请求和失败回滚分别由更新服务、浏览器和更新助手测试覆盖。旧版本只有 ZIP 时，可在仓库根通过 Python 调用 `tools.build_installer.build(旧版ZIP, 输出目录, 旧版版本号, "10.0.17763")` 准备测试安装器。
5. 首次正式发布前在干净 Windows 用户下交互安装，确认桌面图标选项、启动和 SmartScreen 实际表现。安装器的发布者签名独立于更新清单的 Ed25519 签名。

程序在安装根的 `program` 中，卸载器在同级的 `maintenance` 中。更新助手仅替换 `program` 中除 `data` 外的内容。卸载时不可对安装根或 `program` 使用递归通配删除。
