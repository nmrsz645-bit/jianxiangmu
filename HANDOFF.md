# 建项目监控交接文档

**2.0.8 已正式发布**，增加最近 72 小时清理记录、未检测账户标记和完整账户 ID。旧版本的清理开关与防重复保护继续生效。没有改变重建阈值、账户范围和项目选择规则。后续发布与远程安装分别需要明确授权。

2027-01-01 已同步 [GitHub Release](https://github.com/nmrsz645-bit/jianxiangmu/releases/tag/v2.0.8)、[下载站](https://download.luotuoqiluotuozhaoma.com/#jian-xiang-mu) 和[固定更新通道](https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com/updates/jian-xiang-mu/latest.json)。在隔离副本中使用原版 2.0.5 和 2.0.7 的 Start.cmd 均已验证新版提示、确认安装、自动打开新界面和数据保留。复现这次发布以程序标签为准。接手其他电脑前单独判断其安装目录、运行状态和已有数据。

**当前版本 2.0.8**。获取源码请从 [main](https://github.com/nmrsz645-bit/jianxiangmu) 克隆，复现该版本时核对 tag `v2.0.8`。接手先读 README、AGENTS、本文和[发布指南](docs/RELEASE-GUIDE.md)，再核对工作树、远端和[公开更新清单](https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com/updates/jian-xiang-mu/latest.json)。本机交付物与验收范围见[版本记录](docs/releases/2.0.8.md)。

**原有 2.0.5 和 2.0.7 用户**应在原电脑安全停止后台、退出窗口后，双击最外层 `Start.cmd` 并选择「是」。外层独立更新器负责安装，授权、账户、日志和队列留在本机。不要给使用者发 app.zip 或让其用新装包覆盖工作目录。2.0.6 独立版的手工处理见[升级说明](docs/RELEASE-GUIDE.md#manual)。

## 1. 用途、边界与架构

这是 Windows 本地 Tkinter 桌面程序，不是云服务。它读取当前电脑上由使用者自行导入的千川授权，扫描目标账户的项目和单元；最高 `_数字` 尾缀项目达到默认阈值 88 时，创建下一个项目并复制源项目最新单元。

流程为：桌面界面保存本机配置并调用授权脚本 → 授权脚本向千川接口交换 Token → 后台 worker 定期调用项目/单元接口 → 状态和失败队列写入本机 `data/`，日志写入本机 `logs/` → 界面读取这些本地状态并展示。

本仓库不保存也不应获取任何真实 APP_ID、Secret、回调地址、Token、账户 ID、浏览器登录资料、业务数据或日志。当前版本已移除源码内置账户 ID；无手动账户列表时，只使用本次授权返回的账户数据或使用者本机配置的账户字段。

## 2. 目录与关键模块

| 位置 | 作用 |
| --- | --- |
| `app/manager_gui.py` | Tkinter 界面、授权和账户输入、启动/停止 worker、开机自启操作。冻结后的 EXE 从自身目录作为数据根目录。 |
| `app/update_notice.py` | 只读查询公开清单，比较版本和提示原目录操作。不会调用安装器、访问账户或改写授权。 |
| `tools/pack_release.py` | 固定公开原版启动器，生成白名单程序包、完整包、逐文件 SHA-256 清单。 |
| `tools/check_upgrade.py` | 使用公开 2.0.5 全新隔离副本，检查提示、选择、17 个本地测试文件和升级备份。 |
| `tools/publish_oss.py` | stage 上传版本对象，verify 读回核验，activate 备份清单并切换旧客户端入口。 |
| `app/project_monitor.py` | 千川 HTTP 客户端、项目组/尾缀规则、项目与单元创建、失败队列、worker CLI。默认扫描间隔 600 秒、失败重试间隔 180 秒。 |
| `app/project_cleanup.py` | 30 个项目触发上限，每批最多 6 个。负责候选排序、本机开关、扫描互斥、待核对记录和清理复查。 |
| `app/cleanup_history.py` | 兼容 2.0.7 专用日志，按批次起始时间筛选、汇总和清除超过 72 小时的历史，独立于防重复保护。 |
| `app/status_panel.py` | 读取本机扫描快照、失败队列和日志，识别 worker 进程并生成状态数据。 |
| `scripts/import_qianchuan_auth.ps1` | 从本机接口文本读取授权信息、换取 Token，并将结果写入被忽略的 `config/` 与 `data/`。只能由当前使用者在本机运行。 |
| `scripts/probe_qianchuan.ps1` | 授权导入过程调用的千川 API 探测和本机状态写入。 |
| `scripts/build_desktop_release.ps1` | 使用 PyInstaller 生成 `release/建项目监控-<版本>`，复制 EXE、`_internal/`、`scripts/`、使用说明和版本文件。 |
| `scripts/install_startup.ps1`、`uninstall_startup.ps1`、`startup_status.ps1` | 当前 Windows 用户的开机自启管理；优先计划任务，失败时使用启动文件夹。 |
| `scripts/watchdog*.bat`、`scripts/watchdog_mutex.ps1` | 源码模式下的 watchdog 和单实例锁；Release GUI 启动 worker 时不依赖它们。 |
| `tests/` | `unittest` 风格测试，由 pytest 运行。 |
| `release_template/` | 会被复制到 Release 的 `使用说明.txt` 和 `version.json`；不得放入任何本机配置文本。 |

## 3. 环境、启动、测试与构建

经本轮验证的环境是 Windows、Python `3.13.17`、pytest `9.2.0`、PyInstaller `6.22.3`。应用运行时只使用 Python 标准库，开发依赖为 pytest 和 PyInstaller。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe app\manager_gui.py

$env:PATH = "$PWD\.venv\Scripts;$env:PATH"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build_desktop_release.ps1
```

2.0.8 发布前本地 135 项测试及 38 个子测试通过。2.0.7 增加了离线业务测试、异常恢复测试、窗口与接口验证，详见 [项目清理与验收](docs/PROJECT-CLEANUP.md)。GitHub Actions 在推送到 `main` 或向 `main` 提交 PR 时，会使用 Windows + Python 3.13 运行同一测试命令并在 Runner 临时目录执行构建。工作流不会发布或修改线上更新清单。

## 4. 本机安全配置与获取方式

使用者在 GUI 的 **授权配置** 输入以下内容，程序在本机根目录创建被 `.gitignore` 排除的接口文本，并在导入后创建私密配置与 Token 文件：

```text
APP_ID
<使用者本人在千川/OceanEngine 已获授权应用中取得的数字 APP_ID>
Secret
<同一应用的 Secret>
callback_url: <该应用登记的完整回调 URL，且带 auth_code 参数>
```

APP_ID、Secret 和完整回调地址只能由有权管理该千川/OceanEngine 应用的当前使用者从其官方应用配置和授权流程取得。维护者不得索要、伪造、猜测、提交或迁移这些值。账户 ID 由使用者在 GUI 的 **账户与项目** 自行填写；留空时程序使用当前授权返回的账户。

以下路径永远不应被读取、打印、提交、上传、打进 Release 或在升级时覆盖：`config/`、`data/`（尤其 `tokens.json`、失败队列、扫描快照）、`logs/`、根目录及 `release_template/` 中的 `千川接口.txt`、`账户ID.txt`、`项目名称.txt`。任何创建项目请求/响应日志也可能含业务信息。

## 5. 以后怎样发布，如何确认旧用户收得到

1. 开发分支修改 `release_template/version.json`、说明和业务测试。核对数据保护、新版本号和程序路径，在独立目录完成构建。发布 CLI 登录只用当前电脑授权的官方工具。不要提交或输出凭据。
2. 按[完整命令](docs/RELEASE-GUIDE.md)运行 `tools/pack_release.py`，固定使用公开原版 2.0.5 ZIP 中的启动层。`jian-xiang-mu-<版本>.zip` 给新用户，`app.zip` 给更新器，二者不能互换。包外保留 SHA256SUMS.txt 和 latest.json。
3. 明确授权后用 `stage` 写入阿里云 OSS 版本目录，先用 `tools/check_upgrade.py` 在隔离副本分别验证拒绝和接受，确认资料与备份。查看原机以外的独立新装目录能否从最外层启动。
4. 用已审查的提交更新 GitHub main，确认 Windows CI，创建新 tag 和 Release，上传完整包及校验文件。同步独立下载站的建项目监控卡片，校验线上附件。发布到 GitHub 不会自动修改 OSS。
5. 最后用 `activate` 比对旧清单 SHA-256 并备份后更新 `updates/jian-xiang-mu/latest.json`。用 `verify` 和 `check_upgrade.py --live` 再查一次。只有正式入口能被原版 2.0.5 识别才说明旧用户具备收取条件。已经运行的 2.0.5 不会主动轮询。
6. 从 2.0.7 起，完整版还能在界面左下角检查更新。开关启用时窗口启动约 15 秒后及每 6 小时只读检查。发现新版只显示提示，安装时仍由原 Start.cmd 拉起确认框。开机自启 worker 不负责安装。
7. 升级后可能生成 `app.previous`，包含旧授权和历史数据，必须按私密文件处理。回滚不得覆盖已经更新的 Token、账户、失败队列及清理保护。版本回退不能撤销平台删除。

## 6. 已完成、未完成与已知限制

2.0.7 新增“项目清理”页。用户点击“开启自动清理”并确认后才启用。先用只读预览核对项目名、创建时间和状态。删除的对象是当前账户的项目，按真实创建时间跨组排序，包含启用中的项目。保留原有 88 单元重建及最新单元复制逻辑。授权、自启脚本兼容与 EXE 同级或包根的 `scripts` 目录。

历史版 2.0.7 已在 [GitHub](https://github.com/nmrsz645-bit/jianxiangmu/releases/tag/v2.0.7)、[下载站](https://download.luotuoqiluotuozhaoma.com/#jian-xiang-mu) 和旧客户端固定通道发布。此前从原版 2.0.5 的 Start.cmd 经正式通道升级到 2.0.7 界面的完整流程已在隔离环境验证，详见[发布后验证记录](docs/releases/2.0.7.md)。后续文档提交不会改变标签指向，复现历史安装包请以 v2.0.7 为准。

此前经单独授权在旧机只读核对过平台项目列表字段和排序。本次发布未在真实账户上试删或重建，未在客户机直接安装。实际授权有效性、删除权限、名额释放延迟和旧电脑就地升级仍需现场确认。未经明确授权不得操作生产账户或替客户安装。

未签名的 EXE 可能触发 SmartScreen。同目录扫描锁不能跨电脑或不同目录协调，请勿同时运行多份程序清理同一账户。自动清理打开时，失败队列损坏会阻止清理，保留原文件供本机核对。关闭时沿用旧版损坏文件备份机制。普通日志按文件修改时间清理，清理历史按每条记录及其批次开始时间保留最近 72 小时，待核对保护不随历史清理。

## 7. 后续修改入口

修改清理或防重复逻辑时，先看 `app/project_cleanup.py`、`prepare_rebuild`、`preview_cleanup` 和 `tests/test_project_cleanup.py`。禁止把候选名单写死。禁止直接按错误文本删除、按单元数排序、将删除 POST 放入通用重试或把真实客户数据写入测试。

- 修改项目命名、阈值、重试或 API 调用：从 `app/project_monitor.py` 和对应 `tests/test_project_monitor.py` 开始；先写失败测试。
- 修改桌面界面或本机配置校验：从 `app/manager_gui.py` 和 `tests/test_manager_gui.py` 开始。
- 修改状态展示或进程识别：从 `app/status_panel.py` 和 `tests/test_status_panel.py` 开始。
- 修改打包内容：同时更新 `scripts/build_desktop_release.ps1`、`release_template/` 与 README，并重新验证候选目录。
- 修改发布版本：先更新 `release_template/version.json`，再测试、构建、审计、tag 和创建新 Release；不要伪造版本或覆盖旧附件。
