# 交接入口

本文件保留给旧会话和旧链接。完整、当前且可维护的交接文档已迁移至 [HANDOFF.md](HANDOFF.md)。

[2.0.8](docs/releases/2.0.8.md) 增加 72 小时清理记录和未检测账户标记。详见 [项目清理与验收说明](docs/PROJECT-CLEANUP.md)。更新渠道及发布步骤见 [发布指南](docs/RELEASE-GUIDE.md)。接手前请依次阅读 `README.md`、`AGENTS.md` 和 `HANDOFF.md`。以下 Git 命令只用于 Git 工作树，纯源码压缩包先核对版本文件及校验值。

```powershell
git status --short --branch
git log -1 --oneline
Get-Content .\release_template\version.json -Raw
```

完成 Python 3.13 虚拟环境和开发依赖安装后，再运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

不要迁移旧电脑的授权、Token、Secret、账户 ID、配置、运行数据或日志。使用核验过的纯源码或完整桌面包，由当前使用者在软件内重新完成授权。
