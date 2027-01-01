# 建项目监控的接手、发布和原地升级

适用于 2.0.7 及后续仍兼容原更新器的 Windows 发布。[2.0.8 验收记录](releases/2.0.8.md)涵盖清理记录与未检测账户标记。先看 [HANDOFF.md](../HANDOFF.md) 和 [2.0.7 验收记录](releases/2.0.7.md)。本页命令使用 PowerShell，上一条命令失败时停下排查。生产上传、发布以及真实电脑安装各自需要对应的明确授权。不要把旧指令视作新一次发布的授权。

## 先弄清三条入口

| 使用方 | 实际入口 | 发布完成的证据 |
| --- | --- | --- |
| 已装 2.0.5 的电脑 | 原目录 `Start.cmd` 调用 `updater/UpdateAgent.exe`，读取[固定更新清单](https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com/updates/jian-xiang-mu/latest.json) | 未改配置的公开 2.0.5 副本收到新版本，选择「是」后校验清单列出的所有程序文件及全部测试资料 |
| 新装用户 | [软件下载中心](https://download.luotuoqiluotuozhaoma.com/#jian-xiang-mu) 的静态卡片，下载完整 ZIP | 线上页面查到正确版本，点击对应链接的下载文件与发布包哈希相同 |
| 维护人员、备用下载 | [源码](https://github.com/nmrsz645-bit/jianxiangmu) 的 main、版本 tag、[GitHub Release](https://github.com/nmrsz645-bit/jianxiangmu/releases) | main 工作流通过，tag 指向该次构建提交，公开附件可下载并校验 |

只发布 GitHub Release 不会通知 2.0.5。历史 2.0.6 就曾出现这种情况。发布时先上传版本目录，再测试、发布源码与完整包、同步网站，最后才切换固定清单。

## 1. 在新 Windows 接手

开发只需 Git 和 Python 3.13。发布还要有 GitHub CLI、阿里云 CLI 及其 ossutil 插件。使用各自官方登录流程，选择有目标仓库与对应 OSS 对象写权限的本机身份。不要向交接人索取访问密钥，也不要打印登录令牌。没有权限时仍可以构建和测试。

```powershell
git --version
py -3.13 -V
# 缺什么才安装什么。安装后重新打开终端。
winget install --id Git.Git -e
winget install --id Python.Python.3.13 -e
Set-Location ([Environment]::GetFolderPath('Desktop'))
git clone https://github.com/nmrsz645-bit/jianxiangmu.git
Set-Location .\jianxiangmu
git status --short --branch
git fetch origin --tags
git log -1 --oneline
git show --no-patch v2.0.8
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

若没有 py 启动器，可用 `& "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe" -m venv .venv`。已有项目先检查未提交的改动，勿用新克隆、强制重置或版本包覆盖。新电脑如需实际运行，使用者本人在软件内重新授权并设置账户，开发和升级测试只用空目录与无效标记。

## 2. 确定版本，测试并构建

创建工作分支。更新 `release_template/version.json`、使用说明、README、HANDOFF 和该版本说明，使用三段数字且高于现有 GitHub 与线上清单版本。保持旧更新协议、启动目录和原机数据位置。每次用新的构建目录，以下变量供后续各段复用。

```powershell
$ErrorActionPreference = 'Stop'
$repo = 'nmrsz645-bit/jianxiangmu'
$py = (Resolve-Path '.\.venv\Scripts\python.exe').Path
$env:Path = "$PWD\.venv\Scripts;$env:Path"
$v = (Get-Content .\release_template\version.json -Raw -Encoding UTF8 | ConvertFrom-Json).version
$r = Join-Path $PWD ("release\publish-$v-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $r | Out-Null
$out = Join-Path $r 'production'
$old = Join-Path $r 'old205.zip'
$oss = 'https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com'
$live = "$oss/updates/jian-xiang-mu/latest.json"
$full = "jian-xiang-mu-$v.zip"
Invoke-WebRequest -UseBasicParsing "$oss/downloads/packages/jian-xiang-mu-2.0.5.zip" -OutFile $old
Invoke-WebRequest -UseBasicParsing $live -Headers @{'Cache-Control'='no-cache'} -OutFile "$r\before.json"
$before = (Get-FileHash "$r\before.json" -Algorithm SHA256).Hash
(Get-Content "$r\before.json" -Raw -Encoding UTF8 | ConvertFrom-Json).version

& $py -m pip check
if ($LASTEXITCODE) { throw '依赖检查失败' }
& $py -m pytest -q
if ($LASTEXITCODE) { throw '测试失败' }
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\build_desktop_release.ps1 -OutputDir "$r\build"
if ($LASTEXITCODE) { throw '构建失败' }
$notes = '请先安全停止后台并退出旧窗口，仍在运行时选否。保留本机授权、账户和运行数据。' # 追加本次真实变化和重要风险
& $py .\tools\pack_release.py --build "$r\build\建项目监控-$v" --shell $old --output $out --notes $notes
if ($LASTEXITCODE) { throw '打包失败' }
& $py .\tools\pack_release.py --verify --shell $old --output $out
if ($LASTEXITCODE) { throw '包校验失败' }
Get-Content "$out\SHA256SUMS.txt"
```

`scripts/build_desktop_release.ps1` 的输出是独立目录，供开发验证。`tools/pack_release.py` 只接受校验值固定的公开 2.0.5 原包作为启动器来源，只复用 Start.cmd、Start-App.cmd、UpdateAgent.exe、enabled.flag 和公开更新器元数据。历史包校验值改变时先核对来源，不能改为任意本机安装目录。

| 产物 | 内容和用途 |
| --- | --- |
| `jian-xiang-mu-<版本>.zip` | 给人下载的完整包。根为 Start.cmd、updater、app、使用说明.txt。程序与版本都在 app 内 |
| `app.zip` | 只供 UpdateAgent 使用。根为 建项目监控.exe、_internal、scripts、Start-App.cmd、version.json，不套 app 目录。禁止在 EXE 旁放使用说明，程序会查找本机接口文本 |
| `latest.json` | notes、url、version、files、sha256。files 是相对 app 的每个文件的 SHA-256 映射，路径用正斜杠。url 指向该版 app.zip |
| `SHA256SUMS.txt` | 整包、app.zip 和清单的 SHA-256，供独立核验 |

严禁从使用过的安装目录、app.previous 或其他电脑打包。不得上传 config、data、logs、千川接口.txt、账户ID.txt、项目名称.txt、Token、真实回调地址、浏览器资料、账户快照或任何私密内容。发布工具在 tools 下，不随桌面包分发。PyInstaller 构建可能产生不同哈希，已验证的原包应贯穿同一次发布。

## 3. 上传版本目录并在 2.0.5 上验收

以下阶段开始写入公网，须已得到发布授权。先核实当前已登录的官方 CLI、有权限的 GitHub 账号和正确的 OSS 目标。CLI 不在 PATH 时用程序完整路径。阿里云子命令可加 `--aliyun <CLI路径> --profile <本机已授权配置名>`，不要把本机配置名或密码写回仓库。

```powershell
gh auth status
aliyun version
aliyun ossutil version
& $py .\tools\publish_oss.py stage --shell $old --output $out
if ($LASTEXITCODE) { throw '版本对象上传或读回失败' }
& $py .\tools\check_upgrade.py --shell $old --output $out --choice decline
if ($LASTEXITCODE) { throw '暂不更新测试失败' }
& $py .\tools\check_upgrade.py --shell $old --output $out --choice accept
if ($LASTEXITCODE) { throw '原地更新测试失败' }
```

1. `stage` 只创建固定 bucket `luotuoruanjiangengx`（北京区域）下 `updates/jian-xiang-mu/<版本>/` 的 app.zip、latest.json、SHA256SUMS.txt 和 `downloads/packages/jian-xiang-mu-<版本>.zip`，逐一通过 HTTPS 下载比对。内容相同可重跑，版本路径冲突必须停止。此时原机仍读旧清单。
2. `check_upgrade.py` 每次解压一个全新的公开 2.0.5 到专用临时目录。预验收只在这个副本把清单指向版本目录。看清弹窗中的版本，第一次选「否」，第二次选「是」，确认完成。工具检查 17 个无效标记、程序哈希和 app.previous 备份。拒绝更新时也必须实际看到提示才能算通过。任何失败均不得切换线上清单。
3. 独立下载完整包，核对 SHA-256，解压到全新目录。从 Start.cmd 启动，核对标题版本、项目清理默认关闭、账户未配置和正常退出。不得在生产客户端试验、导入授权、点击立即扫描或实际删除。确认组件可用后提交审核过的变动。升级时使用原版启动器，不能要求旧版支持新开发的协议。

2.0.8 及以后需要同时验证带清理功能的升级来源。将公开 2.0.7 完整包按[原版校验值](https://luotuoruanjiangengx.oss-cn-beijing.aliyuncs.com/updates/jian-xiang-mu/2.0.7/SHA256SUMS.txt)核对后，解压到独立空目录。只用合成名单及无效文件验证清理开关、待核对保护、专用日志与账户状态。每次接受和拒绝测试都用新副本。预验收只在该副本指向版本清单。切换固定入口后再用原配置从 Start.cmd 安装，核对全部程序文件、合成标记及回退副本。不得取用真实安装中的私密文件。

## 4. 同步 GitHub、下载站

只暂存本次审核过的源码和文档，查清 Git 差异、测试、构建与发布包的一致性。不要提交虚拟环境、安装包、个人备份和私密数据。按仓库方式让已审查提交进入 main。GitHub Actions 只测试和临时构建。确认成功后再打新标签，禁止覆盖现有标签、修改历史附件或强制推送。

```powershell
git fetch origin --tags
if ($LASTEXITCODE -or (git status --porcelain) -or ((git rev-parse HEAD) -ne (git rev-parse origin/main))) { throw '先核对工作树和远端 main' }
$commit = git rev-parse HEAD
gh run list --repo $repo --commit $commit --workflow tests.yml
# 确认该提交对应 Windows 工作流已成功，发布说明写到下面的 notes.md。
git tag -a "v$v" HEAD -m "建项目监控 $v"
if ($LASTEXITCODE) { throw '不可覆盖已有标签' }
git push origin "refs/tags/v$v"
if ($LASTEXITCODE) { throw '标签未上传' }
gh release create "v$v" "$out\$full" "$out\SHA256SUMS.txt" --repo $repo --verify-tag --title "建项目监控 $v" --notes-file "$r\notes.md"
if ($LASTEXITCODE) { throw 'GitHub Release 失败' }
gh release download "v$v" -R $repo --pattern $full --dir "$r\github"
if ($LASTEXITCODE -or (Get-FileHash "$r\github\$full").Hash -ne (Get-FileHash "$out\$full").Hash) { throw 'GitHub 附件异常' }
```

发布说明写清功能影响、风险、是否默认启用、原机升级步骤、完整 ZIP 的文件名及 SHA-256。GitHub 自动生成的源码包不含 EXE。若本机只登录了 Git Credential Manager，Git 可通过现有身份推送。Release 用已授权的 GitHub CLI 或官方仓库发布工具，严禁打印或提交凭据。

下载站是独立的 [software-download-center](https://github.com/nmrsz645-bit/software-download-center) 仓库。用干净的 main，检查是否有其他人已更新。只改 `index.html` 的 `#jian-xiang-mu-download`、`#jian-xiang-mu-version` 和 `#finder-info-jian-xiang-mu` 校验链接。下载地址为 `$oss/downloads/packages/$full`，校验地址为 `$oss/updates/jian-xiang-mu/$v/SHA256SUMS.txt`。卡片从详情的 .meta 提取版本，不必修改 finder.js。审查差异再推送，等 Pages 生效。线上用“建项目”“千川”搜索，核对版本和下载哈希。旧 bucket 根目录或 downloads 内的历史 catalog.json 未被该页面或旧更新器读取，无需改动其他产品清单。

## 5. 最后切换旧客户端正式入口

只在前面均通过后执行。确认没有其他维护者同时发布。`activate` 会验证所有远程版本对象、旧清单哈希和版本递增，先在 `$r\channel-backups` 备份公开旧清单并再次核对，再写固定 latest.json。检查与 PUT 之间没有分布式锁，必须避免并发写入。

```powershell
& $py .\tools\publish_oss.py activate --shell $old --output $out --expected-live-sha256 $before
if ($LASTEXITCODE) { throw '切换失败或结果不确定，先查线上内容，勿盲目重试' }
& $py .\tools\publish_oss.py verify --shell $old --output $out
if ($LASTEXITCODE) { throw '线上版本对象异常' }
& $py .\tools\check_upgrade.py --shell $old --output $out --live --choice decline
if ($LASTEXITCODE) { throw '正式渠道暂不更新测试失败' }
& $py .\tools\check_upgrade.py --shell $old --output $out --live --choice accept
if ($LASTEXITCODE) { throw '正式渠道旧版升级失败' }
```

`--live` 不修改 2.0.5 的公开配置，实际请求固定 HTTPS 清单。验收检查版本弹窗及接受后的文件。完成后在交接记录写明提交、测试范围、下载结果、线上清单、隔离验收和真实电脑是否已安装。未经明确授权不远程关闭客户机或替用户选择更新。

<a id="manual"></a>
## 6. 用户现场操作、排障和回退

- **原机 2.0.5 或 2.0.7**。先安全停止后台，等当前扫描结束并退出所有窗口。在同一安装目录双击最外层 Start.cmd。确认更新后核对标题、授权状态、完整账户顺序、升级前的清理开关和待核对保护状态。检查无误再由使用者按需启动后台。旧文件夹名称可能仍带 2.0.5，实际版本看 app/version.json 和窗口标题。
- **没有提示**。先确认原版外层 Start.cmd、updater/UpdateAgent.exe、updater/enabled.flag 和版本文件存在，网络能访问固定清单，版本号更高。直接打开 EXE、app/Start-App.cmd、登录自启 worker 或一直不退出的 2.0.5 不会检查。若用户主动禁用，不要擅自重新开启。2.0.7 起界面只读取版本并提示，不主动安装。
- **独立 2.0.6 桌面包**。没有外层更新器时，先停稳，原机做好受控备份并核对目录。保留原 EXE 所在目录中的所有私密文件，按原布局只更新 EXE、_internal 和包根 scripts、version.json、说明。不要把完整包的 app 解压覆盖旧目录，不要另开无资料的新目录误判为数据丢失。需要接入外层更新时应单独确认现场目录和迁移方案，不自动跨目录复制资料。
- **发布异常**。先暂停继续推广。核对线上版本仍是本次问题版、旧清单备份哈希准确且旧 app.zip 仍有效。经明确授权后，只将备份写回 `oss://luotuoruanjiangengx/updates/jian-xiang-mu/latest.json` 并读回校验。网站需要撤回时在其仓库恢复本产品原有卡片，避免覆盖他人的后续提交。保留已发布版本对象，另发更高修复版。还原清单只阻止后续升级，不能自动降级已装用户。
- **原机升级异常**。停止监控和窗口，保留当前 app 及 app.previous，二者都可能含真实授权。核对启动路径、写权限、文件占用、磁盘空间。不能直接用旧备份覆盖现有授权、账户、待核对保护、队列或日志，不能把 app.previous 发给其他人。需要现场恢复时先取得明确授权，保留最新私密资料，仅恢复相容程序文件。软件回退无法恢复平台上已删除的项目。
