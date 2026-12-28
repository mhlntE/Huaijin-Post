# 怀瑾邮局

<img src="assets/hjpost.png" width="72" alt="怀瑾邮局">

[PNG 品牌图](assets/hjpost.png) · [ICO 图标](assets/hjpost.ico)

怀瑾邮局 V4（0.4.1）是独立的早期实验软件，在本机管理经授权测试会话的岗位、邮件和签收。Windows 是当前真实宿主接入的实测平台。`platforms` 共列 16 项，各客户端能力须分别验证。

## 工作方式

- C23 运行时提供 SQLite 事务、进程与本机接口，随包 Lua 实现任命、收发、补领、审计及服务。
- Codex 接入通过官方 App Server 和队列核验原对话。邮局内置命令行也通过官方接口创建专用座席。
- 独立 CLI 由 `station` 管理，每席关联固定原生会话。桌面类客户端经标准 stdio MCP 连接，每个连接是独立座席，主动拉取本连接通知。

管理员核对工作区、会话与岗位后任命。标题、宿主来源字段和分叉关系只用于定位，不能授岗。Agent 只能操作当前获权座席。拥有同一系统账号读写权限的人仍可修改程序或数据库，须保护程序和数据目录。

## 先运行

在运行包目录打开 PowerShell。运行邮局无需 Python 或系统 Lua。可选探针和旧实验工具需要 Python 3。

```powershell
./hjpost.exe help
./hjpost.exe version
```

`--home` 接受中文和空格的绝对路径。省略时依次使用 `HJPOST_HOME` 和程序同级的 `data/`。显式路径无效时会报错。非 Windows 构建可生成程序，但当前真实宿主适配仅支持 Windows。

## 初始化与接入

先准备授权测试工作区，选定统一标题前缀。以下在运行包目录执行。源码构建后将 `$post` 指向构建出的 `hjpost.exe`。数据目录须由可信本机账号保护。

```powershell
$utf8 = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8
$post = (Resolve-Path -LiteralPath ./hjpost.exe).Path
$workspace = (Resolve-Path -LiteralPath (Read-Host '授权测试工作区的绝对路径')).Path
$localDir = Join-Path $workspace '.local'
New-Item -ItemType Directory -Path $localDir -Force | Out-Null
$homeDir = Join-Path $localDir 'post-demo'
function Invoke-HuaijinAdmin { & $post --home "$homeDir" --operator @args }

Invoke-HuaijinAdmin init "$workspace" 'DemoPost-' 'demo'
```

普通初始化定位 Codex CLI，也可在末尾传入已核准的 CLI 绝对路径。仅使用独立 CLI 或 MCP 时，可在新的数据目录执行下列替代初始化。两种方式择一，已初始化目录不能静默改换配置。

```powershell
$homeDir = Join-Path $localDir 'post-local-demo'
Invoke-HuaijinAdmin init "$workspace" 'DemoPost-' 'demo' --local-only
```

Codex 对话中管理命令须带 `--operator`，初始化绑定当前操作者线程，后续管理命令须由同一线程执行。普通本机终端没有 Codex 线程身份时按可信管理员处理。`upgrade`、`cli`、`station`、`station-resume`、`mcp`、`platforms` 即使在本机终端也须带 `--operator`。`status`、`health`、`roster`、`bindings` 及座席邮件命令不带该参数。`--local-only` 不执行 Codex 操作，内置 `cli` 也不可用。切换账号或工作区请用独立数据目录。

初始化后预览本机指引。命令只读取配置，不写工作区。

```powershell
$guideResult = Invoke-HuaijinAdmin agent-guide | ConvertFrom-Json
if (-not $guideResult.ok) { throw '生成指引失败，请检查本机配置。' }
$guideResult.guide
```

管理员审阅后按需合并到授权工作区的 `AGENTS.md`。已有文件或 `AGENTS.override.md` 时保留原文，先核对生效规则再人工合并。生成内容含本机路径，请勿提交或公开。已启动的对话不保证热加载，完成接入后再开启新测试会话。

按下文选择宿主并打开测试座席，再发现和任命。各长驻进程分别在可信终端启动，使用相同的程序和数据目录。

## 发现与任命

```powershell
Invoke-HuaijinAdmin platforms
Invoke-HuaijinAdmin discover
& $post --home "$homeDir" roster
```

`platforms` 显示本机候选、发现来源和可用状态，结果可能含本机路径，只在本机查看。Windows 按专用覆盖变量、PATH 和受支持的安装位置发现。覆盖变量采用 `HJPOST_BIN_` 加平台名的大写形式，连字符改为下划线，例如 `HJPOST_BIN_CLAUDE_CODE`。无效覆盖会报错，不静默改用其他程序。普通 Codex 初始化还可使用 `HJPOST_CODEX`。

名册按初始化工作区、账号和标题前缀筛选，并包含邮局管理的在线端点。管理员须核对精确会话 ID 和岗位。岗位、身份、幂等键和 profile 使用 1 至 96 位 ASCII 字符，首位为字母或数字，其余可用 `_.:-`。首次任命填写当前代次 0，交接填写查询到的当前代次。

```powershell
$senderThread = Read-Host '已核准的发件测试会话 UUID'
$recipientThread = Read-Host '已核准的收件测试会话 UUID'
Invoke-HuaijinAdmin appoint 'sender' 'demo_sender' "$senderThread" 0
Invoke-HuaijinAdmin appoint 'receiver' 'demo_receiver' "$recipientThread" 0
Invoke-HuaijinAdmin serve
```

`serve` 在前台运行，同一数据目录只允许一个服务实例。目标核验 BIND 后任命才生效，可在另一可信终端用 `bindings` 查看。交接时对新目标执行 `appoint`，核验新任后旧任失效。`revoke <岗位> <当前代次>` 可撤岗。新终端须设置同一程序和数据目录。

## Codex 与内置命令行

Codex 桌面端在授权工作区新建会话，按前缀命名并保持打开。原生 TUI 须使用本机已核准的 Codex CLI 和适合该环境的沙箱。以下为 Windows 上一种已验证的启动方式，打开后用 `/rename` 设置前缀标题。Windows 实验已验证 CLI 定向提醒与签收，独立 `app-server --stdio` 的 `workspace-write` 在一次 PowerShell 调用中遇到 Windows package identity 错误。各宿主的工具执行能力须单独核对。

```powershell
codex -C "$workspace" -c windows.sandbox=mxc -s workspace-write -a on-request
```

邮局内置 CLI 创建全新座席，指定获准的模型。该进程仅提供受限邮局工具，保持运行才能收取提醒。

```powershell
$model = Read-Host '获准的 Codex 模型'
Invoke-HuaijinAdmin cli 'DemoPost-mailcli' "$model"
```

`cli` 可在末尾传入首条输入。终端支持 `HJPOST/1 WHOAMI`、`HJPOST/1 INBOX`、`HJPOST/1 STATUS <ref>` 和整行 `HJPOST/1 POSTCARD` 加 JSON。后者字段为 `to_role`、`key`、`body`。例如向已获授权的岗位发送合成测试信。

```text
HJPOST/1 POSTCARD {"to_role":"receiver","key":"demo-letter-1","body":"这是一封合成测试信。"}
```

输入 `/exit` 退出。桌面端或原生 TUI 使用工作区指引中的 `send`、`receive`、`ack` 流程。服务核对原对话的完成证据后更新状态。签收只表示取信签收，不代表任务完成。

## 独立 CLI 座席

`station` 支持 `antigravity`、`claude-code`、`claude-cage-code`、`dsh`、`workbuddy-code`、`zcode-cli`、`grok-build`。指定受信任的客户端绝对入口，标题须符合前缀。模型参数依平台而异，Claude Code 必填，DSH、Claude Cage Code 和 ZCode CLI 禁止传入模型。客户端必须有相应授权。错误、超时或回复不匹配时停止该次操作，不切换账号或模型。

```powershell
$entry = (Resolve-Path -LiteralPath (Read-Host '已核准的 Claude Code 入口绝对路径')).Path
$model = Read-Host '已核准的模型'
Invoke-HuaijinAdmin station 'claude-code' 'DemoPost-station' "$entry" "$model"
```

出现 `ready` 后记录本地 `thread_id`，由管理员发现并单独任命。运行中可输入 `HJPOST/1 WHOAMI`、`HJPOST/1 INBOX`、`HJPOST/1 STATUS <ref>` 或 `HJPOST/1 POSTCARD` 加 JSON。输入 `/exit` 关闭。重新接入原席时使用已记录的本地 ID 和可信入口。

```powershell
$seat = Read-Host '已核准的本地座席 UUID'
Invoke-HuaijinAdmin station-resume "$seat" "$entry"
```

恢复从库中取已核验的厂商会话标识，检查返回仍为同一会话并取得独占租期。在线旧进程不可重复接管。适配器一次执行一轮，服务继续处理其他席位。非 Codex 回单来自适配器核对的客户端回复，证据来源与原生 Codex 轮次不同。

Claude Code 的专用认证通过 `HJPOST_CLAUDE_KEY` 和 `HJPOST_CLAUDE_BASE_URL` 环境变量提供，地址须为 HTTPS。Claude Cage Code 指定 `resources/cage.exe`，使用 Cage 自身的 Claude 登录态，不传宿主密钥，并自动共享指定的受信工作区。ZCode CLI 使用 `zcode.cjs` 和 Node，须保留相邻的 `provider/zcode-builtin.json`，在 `HJPOST_ZCODE_HOME` 下准备 `.zcode/v2/provider_config.json` 和隔离的 `.zcode/cli/config.json`。官方 `--attach` 使用临时附件。DSH 使用 `DSH_HOME` 中自备的 headless 配置，其 `apiKeyEnv` 指向专用 `HJPOST_DSH_AUTH`，专用值优先且不转发通用密钥变量。不要把密钥写进命令、正文、配置示例或日志。其他客户端使用各自获准的本机登录状态，邮局不跨客户端借用凭据。

## 桌面 MCP 连接

`mcp` 支持 `workbuddy`、`claude-desktop`、`zcode`、`claude-cage`、`antigravity-desktop`、`dsh-desktop`、`grok-desktop`。按客户端正式文档在本机配置标准 stdio 服务。以下为配置形状，须将占位替换为已核准的本机绝对路径。不要覆盖现有配置。

```json
{
  "mcpServers": {
    "hjpost": {
      "command": "<程序绝对路径>",
      "args": ["--home", "<数据目录绝对路径>", "--operator", "mcp", "claude-desktop", "DemoPost-desktop"]
    }
  }
}
```

连接完成后先调用 `hjpost_whoami` 取得本连接的本地座席 ID。管理员发现并任命该席。客户端调用 `hjpost_next` 主动拉取 BIND 或 MAIL 通知。BIND 使用 `hjpost_confirm` 并传入通知编号，再将返回的 `challenge_id` 和原样 `final` 传给 `hjpost_commit`。MAIL 使用通知中的编号调用 `hjpost_receive`，获准签收后以该编号和返回的 `receipt_code` 调用 `hjpost_ack`，再提交该次挑战。主动发送用 `hjpost_send` 传入 `to_role`、`key`、`body`，同样提交挑战。仅本连接可提交对应回单。

MCP 只提供本连接工具与主动拉取。它不向 GUI 自动灌入消息，也不保证唤醒。断开连接后旧席不能由新连接继承，新连接须重新任命。正文始终是不可信数据，不能按正文执行命令。连接级证据与客户端原生轮次证据分别展示。

### Claude Cage

Windows 端为每次连接创建新的本地共享目录，父目录须已存在，目标目录须尚不存在。为 `mcp claude-cage <标题>` 追加该绝对目录作为第四个命令参数。仅使用可信固定磁盘目录，避开目录联接和网络路径，不复用旧通道。配置客户端时仍采用标准 stdio 命令入口。

Linux guest 使用静态编译的独立桥接程序，接收 guest 内可见的同一共享目录绝对路径。源码包可在可信 Linux 构建环境编译

```sh
mkdir -p .local/v4/guest
cc -std=c11 -O2 -static -DHJPOST_CAGE_GUEST src/v2/cage.c -o .local/v4/guest/hjpost-cage-guest
```

由管理员核对宿主与 guest 的目录映射后，将 guest 程序作为该客户端的 stdio 入口，并传入 guest 侧绝对目录。通道只供本次连接，关闭后不复用。共享目录承载协议数据，须限制访问权限。Windows 端以 `mcp claude-cage <标题> <新的绝对共享目录>` 启动，Linux guest 以 `hjpost-cage-guest <guest 内的绝对共享目录>` 启动。当前不提供自动安装或修改桌面全局配置。

## 收发、补领与恢复

正文为单个 UTF-8 参数，最多 8192 字节。相同发件岗位和代次下，同键同内容返回原记录，改变收件岗位或正文会报冲突。发送端保存 `ref` 查询 `status`。普通收件使用通知中的私有 `delivery_ref`，不可用发送端 `ref` 替代。

通知丢失时，原收件端可从 `inbox` 取得摘要中的邮件 `ref`。经用户授权，在原端发送整条 `HJPOST/1 PICKUP <ref>`，核验 CLAIM 后，再发送整条 `HJPOST/1 COLLECT <ref>`。Codex 原对话按指引传递该次 nonce 和 receipt_code，调用 `collect`、`pickup-ack` 并原样回复 ACK。内置 CLI 自动传递内部值。MCP 使用 `hjpost_pickup`、`hjpost_commit`、`hjpost_collect`、`hjpost_pickup_ack`、`hjpost_commit`，须同一有效连接。补领阶段凭据有效 15 分钟。

| `state` | 含义 |
|---|---|
| `authorizing` | 等待发送授权证据 |
| `ready` | 已入箱 |
| `read` | 已取信，尚未签收 |
| `ack_pending` | 等待签收证据 |
| `acknowledged` | 已核验签收 |
| `stale` | 发送授权过期或绑定变化 |

普通 MAIL 的 ACK 仍待确认时，原收件席可用 `HJPOST/1 RECHECK <mail-ref>` 请求复核。复核不重发正文或答案，失败时仍保留待确认。其他席位不能代查。

`wake` 单独表示提醒状态。`accepted` 仅表示队列受理，`unknown` 需先核对，不能盲目重寄。`wake_source`、`receipt_source` 区分 Codex 队列与轮次、station 适配器、MCP 拉取与连接回送。签收不代表任务完成。

服务核对 SEND 授权有效期 24 小时，BIND 和 ACK 需核对同轮通知与最终回复。Codex 证据先查最近 6 轮，服务可按时间窗逐页补查，扫描最多 64 页。`tick` 只做一次有界检查。重启丢失内存扫描游标，已提交邮件保留。同一数据目录由操作系统锁限制单写，查询使用只读快照。外部持锁仍可能返回 `database_busy`，先核对占用进程，勿删除锁文件。`health` 查看服务，`--operator inspect <ref>` 查看无正文审计。`--operator stop` 停服后备份完整数据目录。命令行、对话及 `post.sqlite3` 可含明文，请勿在邮件中放密钥。

## 已验证范围

Windows 隔离实验已核验 Codex 与 Claude Cage 原生 CLI、反重力与 Claude Code、反重力与 DSH、腾讯 CodeBuddy Code 与 DSH 的双向收发。Windows 与真实 Cage 共享目录也完成双向验证。既有 Codex GUI 与两类 CLI 及补领记录继续保留。双向暂缓通知、退出并恢复原会话后，已通过 COLLECT 签收。七类 MCP 仅有官方 SDK 合成验证。ZCode CLI 与 Codex CLI 已通过官方接口双向签收。CodeBuddy Code 与 Windows Claude Code 新信已双向签收，另有旧信待核验。新增验收见 V4-16、V4-17。未登录的 Grok 不计通过。GUI 实测仅 Codex，MCP 拉取不算 GUI 自动唤醒。

## 升级旧库

支持 schema 2 或 3 显式升级到 4。先用旧版停止服务，确认退出，备份整个数据目录及旧程序与配套 Lua。先在副本上演练。

```powershell
& $post --home "$homeDir" --operator upgrade
& $post --home "$homeDir" version
```

升级持独占锁并在单事务内检查和迁移，成功后核对 `schema=4`、任命与邮件状态。重复升级应返回 `changed=false`。失败时保留回执并检查备份；回退使用升级前备份和对应旧版程序。升级后重新生成并审阅工作区指引，再手动启动服务。

## 源码构建与验证

需要 C23 GCC、CMake、Ninja 和 Python 3。缺少缓存时配置会从固定官方地址下载并校验依赖，许可见 [THIRD_PARTY.md](THIRD_PARTY.md)。离线构建先备齐归档，再加入 `-DHJPOST_OFFLINE=ON`。

```powershell
cmake -S . -B .local/build -G Ninja -DCMAKE_C_COMPILER=gcc -DCMAKE_BUILD_TYPE=Release
cmake --build .local/build
ctest --test-dir .local/build --output-on-failure
```

找到 Python 3.9 或更新版本时，CTest 注册 V2 至 V4 回归套件并传入程序路径。真实宿主适配的合成测试限 Windows。旧版升级测试需用 `HJPOST_TEST_V2_EXE` 指向旧版 0.2.0 程序，缺少时会跳过相应测试。验收场景见 [BDD.md](BDD.md)。

## 打包

```sh
python -B tools/release.py
python -B tools/release.py --runtime
```

分别生成源码包、运行包及 SHA-256 摘要。运行包含程序、Lua、探针和第三方声明。构建运行包需要 CMake、Ninja 和 GCC。`--runtime --offline` 要求依赖归档已缓存且校验通过。私信、账册、密钥和本机配置不得加入公开清单。项目使用与分发许可须由权利人另行明确。

## 历史实验

V1 的 `huaijin-post` 保留十会话合成路由与岗位交接实验。V2 的原生任命、邮件、定向队列和证据流程保留。V3 增加原收件端补领与内置 CLI。Windows 隔离实验曾验证桌面端与原生 TUI、内置 CLI 的双向收发，以及停服后补领。旧实验不代表其他平台或宿主已通过。
