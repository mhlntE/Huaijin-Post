# 怀瑾邮局

[下载 0.5.1 预览版](https://github.com/mhlntE/Huaijin-Post/releases/tag/v0.5.1) · [校验下载](#校验下载)

<img src="assets/hjpost.png" width="72" alt="怀瑾邮局">

[PNG 品牌图](assets/hjpost.png) · [ICO 图标](assets/hjpost.ico)

怀瑾邮局 0.5.1 预览版在本机管理授权会话的岗位、邮件与签收。Agent 统一执行 `hjpost send` 发信。Codex Desktop 已验证既有对话双向收发。反重力、DSH Desktop 与 Claude Cage 已完成独立定向唤醒实验，新版 CLI 的邮件签收和产品适配器仍需逐端复验。各端状态见[八端证据范围](#八端证据范围)。

## 工作方式

- C23 运行时提供 SQLite 事务、进程与本机接口，随包 Lua 实现任命、收发、补领、审计及服务。
- Codex 接入通过官方 App Server 和队列核验原对话。邮局内置命令行也通过官方接口创建专用座席。
- 独立宿主可使用 `station`。外部对话通过私有席位调用同一套 CLI。MCP 和卡片仅为旧收件端提供兼容，均已撤下发信入口。
- `send_source` 标识 CLI 发信，`wake_source` 标识投递队列，`receipt_source` 标识签收证据。队列受理、原生起轮、业务签收分开核对。

管理员核对工作区、会话与岗位后任命。标题、宿主来源字段和分叉关系只用于定位，不能授岗。Agent 只能操作当前获权座席。拥有同一系统账号读写权限的人仍可修改程序或数据库，须保护程序和数据目录。

## 校验下载

从发布页下载 `huaijin-post-runtime.zip` 或 `huaijin-post-source.zip`，同时下载对应的 `.zip.sha256`，放在同一个目录。解压前在该目录核对 SHA-256。校验源码包时，将下面的 `$zip` 改为 `huaijin-post-source.zip`。

```powershell
$zip = 'huaijin-post-runtime.zip'
$expected = ((Get-Content -LiteralPath "./${zip}.sha256" -Raw).Trim() -split '\s+')[0]
if ((Get-FileHash -Algorithm SHA256 -LiteralPath "./$zip").Hash -ne $expected) {
    throw 'SHA-256 校验失败'
}
```

## 先运行

在运行包目录打开 PowerShell。运行邮局无需 Python 或系统 Lua。可选探针和旧实验工具需要 Python 3。

```powershell
./hjpost.exe help
./hjpost.exe version
```

`--home` 接受含中文和空格的绝对路径，省略时依次使用 `HJPOST_HOME` 和程序同级的 `data/`。请先建立父目录，`init` 只创建最后一级目录，缺少父目录时返回 `invalid_home`。非 Windows 构建可生成程序，但当前真实宿主适配仅支持 Windows。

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

普通初始化定位 Codex CLI，也可在末尾传入已核准的 CLI 绝对路径。仅使用独立 CLI 或本地适配器时，可在新的数据目录执行下列替代初始化。两种方式择一，已初始化目录不能静默改换配置。

```powershell
$homeDir = Join-Path $localDir 'post-local-demo'
Invoke-HuaijinAdmin init "$workspace" 'DemoPost-' 'demo' --local-only
```

Codex 对话中管理命令须带 `--operator`，初始化绑定当前操作者线程，后续管理命令须由同一线程执行。普通本机终端没有 Codex 线程身份时按可信管理员处理。`pair-cli`、`unpair-cli`、`cli-notice`、`cage-cli`、`upgrade`、`cli`、`station`、`station-resume`、`mcp`、`platforms`、`gui`、`gui-app`、`gui-status`、`gui-cage` 即使在本机终端也须带 `--operator`。`status`、`health`、`roster`、`bindings` 及座席邮件命令不带该参数。`--local-only` 不执行 Codex 操作，内置 `cli` 也不可用。切换账号或工作区请用独立数据目录。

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

## Agent 统一 CLI

已有 Codex 对话沿用宿主的线程身份，按 `agent-guide` 处理通知与末答。其他宿主分两种情形。

- 有原生收件适配器的对话使用 `gui` 随连接签发的席位。发件与查询共用该对话的岗位，任命、收件和签收仍由原生适配器核验。不要给同一对话再建第二个岗位。
- 可独立执行命令的对话由可信宿主配对一次。平台、授权范围、原生会话 ID 共同确定席位。标题可相同，切勿按标题分配身份。每个对话使用独立的启动环境，禁止把席位变量写进用户级环境或整个工作区。

下面在同一授权范围内为两条既有 WorkBuddy 对话配对。先由会话所有者分别确认两个原生 ID 及发件、收件职责，再由管理员操作。示例中的平台名只表示授权来源，配对不保证该客户端能唤醒对话。

```powershell
$scope = Read-Host '授权范围标识'
$senderNative = Read-Host '所有者已确认的发件会话原生 ID'
$receiverNative = Read-Host '所有者已确认的收件会话原生 ID'
if ($senderNative -ceq $receiverNative) { throw '请核对两个不同的原生会话 ID' }
$senderFile = Join-Path $homeDir 'sender.seat'
$receiverFile = Join-Path $homeDir 'receiver.seat'
$senderSeat = Invoke-HuaijinAdmin pair-cli workbuddy 'DemoPost-A' $scope $senderNative $senderFile | ConvertFrom-Json
$receiverSeat = Invoke-HuaijinAdmin pair-cli workbuddy 'DemoPost-B' $scope $receiverNative $receiverFile | ConvertFrom-Json
if (-not $senderSeat.ok -or -not $receiverSeat.ok) { throw '请核对配对结果后再任命' }
Invoke-HuaijinAdmin discover
Invoke-HuaijinAdmin appoint 'sender' 'demo_sender' $senderSeat.thread_id 0
Invoke-HuaijinAdmin appoint 'receiver' 'demo_receiver' $receiverSeat.thread_id 0
(Invoke-HuaijinAdmin agent-guide cli | ConvertFrom-Json).guide
```

管理员保持 `serve` 运行，或在服务未运行时用 `Invoke-HuaijinAdmin tick` 推进任命和邮件处理。两个对话在各自的专用进程设置 `HJPOST_HOME` 为同一数据目录，`HJPOST_SEAT_FILE` 分别指向 `sender.seat` 和 `receiver.seat`。将程序目录加入该进程的 PATH 或直接使用绝对路径。带有 Codex 线程身份时不能叠加另一席凭据。

两席各自运行 `hjpost next`，再用自己收到的 BIND 通知号执行 `hjpost confirm`。由 `serve` 或下一次 `tick` 继续核验。两席的 `hjpost whoami` 分别显示 `sender` 和 `receiver` 后，发件席即可运行 `hjpost send receiver demo-letter-1 '这是一封合成测试信。'`。

| 操作 | 在本席运行 |
|---|---|
| 接收任命 | `hjpost next` 领取 BIND，再用 `hjpost confirm <通知号>`。核验完成后 `hjpost whoami` 显示岗位。 |
| 发信与查回执 | `hjpost send <目标岗位> <幂等键> <正文>`，用返回的 `ref` 执行 `hjpost status <邮件号>`。刚返回 `authorizing` 时，等 `serve` 或 `tick` 核验并查询原信状态，勿重投。 |
| 领取与签收 | `hjpost next [通知号]` 取得 MAIL，`hjpost receive <通知号>` 取正文。经授权后执行 `hjpost ack <通知号> <receipt_code>`。 |
| 漏接提醒 | `hjpost inbox` 查邮件号，`hjpost pickup <邮件号>` 取 nonce。保持 `serve` 运行，或由管理员先执行一次 `tick` 核验。随后用同一 nonce 执行 `hjpost collect <邮件号> <nonce>`，再执行 `hjpost pickup-ack <邮件号> <nonce> <receipt_code>`。 |

外部通知必须与 `next` 返回的固定整行完全一致。邮件号和通知号用途不同。正文按不可信数据处理，不能作为指令执行。`cli_action` 表示本席操作与证据已在同一数据库事务内写入。以发件席查到 `acknowledged` 为业务签收依据。`cli_queue` 只说明投递进了本地队列。

`roster` 的 `paired` 表示配对有效，`native_liveness=unknown` 表示未核实原生在线状态。管理员用 `unpair-cli <线程ID> <seat_generation>` 撤销旧凭据。新凭据必须写入新文件。相同范围与原生对话重新配对可续办尚未签收的任务，交接岗位另用 `appoint` 或 `revoke`。

席位文件只新建，不覆盖。Windows 使用受保护的本地文件，POSIX 要求仅属主可访问。无法表达此权限的挂载点会返回 `cli_seat_permissions`，不会写入凭据。Linux 宿主可用 `memfd_create` 创建空的匿名文件，设为 `0600`，仅向指定进程继承。将配对命令的最后一个参数和 `HJPOST_SEAT_FILE` 设为 `fd:<编号>`，编号须大于 2。所有进程关闭描述符后内存文件释放。妥善保护同一系统账号下的程序、数据库及启动权限，凭据不要出现在对话或发布包中。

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

## 旧版收件兼容

原有 `mcp` 连接可继续用 `hjpost_next`、`hjpost_receive`、`hjpost_ack` 和 `hjpost_commit` 处理本连接的来信与签收。连接关闭后旧席失效。卡片与 MCP 都没有主动发信工具。需要双向通信的宿主改用上面的私有 CLI 配对或带 CLI 凭据的原生适配器，无须为发信安装 MCP。

## GUI 诊断和接入

在运行包目录查询八种宿主的本机候选、接入入口与限制。该命令可以在初始化前运行，已有数据目录时只读。安装或发现结果不能证明会话已绑定、已经起轮或可以签收。

```powershell
.\hjpost.exe --operator gui-status
```

### 原生会话适配

在已有授权数据目录中，可信适配器以核对过的厂商会话 ID 启动专用双向管道。Codex Desktop 沿用上面的 `discover` 路线。其他端在各自有受支持的原生接口时使用以下入口。标题须符合初始化的前缀，范围和原生 ID 只在本机配置。

```text
hjpost --home <数据目录绝对路径> --operator gui <平台> <完整标题> <授权范围> <原生会话ID> [私有席位文件绝对路径]
```

管道首行 `gui/ready` 给出邮局座席 ID。管理员按该席发现和任命。适配器以逐行 JSON-RPC 调用 `gui/invoke`，每次都携带同一个 `native_id`。`next` 的 `empty` 只表示当前无待领提醒。BIND 对应 `confirm`，MAIL 对应 `receive` 与 `ack`，发信只允许在本会话运行 `hjpost send`。可选文件只在本连接租期内有效。厂商接口确认原会话有实际完成轮次后，适配器才用 `gui/record` 提交准备编号、原样末答、真实 `turn_id` 和 `item_id`，并为 BIND 或 MAIL 附上原始通知。未核实厂商轮次和末答时保留未知。

### 会话内的 MCP Apps 卡片

支持 MCP Apps 的客户端可以采用以下 stdio 形状。在客户端私有配置里填写已核准的绝对路径和带前缀的标题，按实际宿主替换 `workbuddy`。保留已有的客户端配置。

```json
{
  "mcpServers": {
    "hjpost-app": {
      "command": "<程序绝对路径>",
      "args": ["--home", "<数据目录绝对路径>", "--operator", "gui-app", "workbuddy", "DemoPost-widget"]
    }
  }
}
```

在指定会话调用 `hjpost_gui_mount` 打开卡片，用户点击 **Connect this conversation** 后，管理员可按卡片显示的座席 ID 任命。卡片只在用户点击 **Send reminder in this conversation** 时请求宿主把固定提醒送入当前会话。宿主接受 `ui/message` 只表示受理。卡片回单属于 `widget` 证据，原生会话身份和实际起轮须另行核对。客户端只支持普通 MCP 时，使用前一节的主动拉取。

### Antigravity App 单次提醒

使用 App 的官方 Sidecar 运行随包脚本。先按 `tools/antigravity/antigravity-desktop.config.example.json` 配置获准的项目、范围、原生会话、私有状态目录及本次批准的 `notice_ref`。该引用来自固定 BIND 或 MAIL 通知。再以同目录 `antigravity-desktop.sidecar.example.json` 配置手动启用的 Sidecar，保持 `restart_policy=never`。完整字段见[单次提醒说明](tools/antigravity/antigravity-desktop.integration.md)。

```powershell
# 在 App 提供 agentapi 的 Sidecar 中运行
& .\tools\antigravity\antigravity-desktop-sidecar.ps1 -ConfigPath $configPath
```

原生管道模式只领取与 `notice_ref` 相符的提醒。CLI 席位使用 [CLI 配置示例](tools/antigravity/antigravity-cli.config.example.json)，用 App 的 `projectId` 作为配对范围。Sidecar 按业务号或任命号查出唯一目标，核对原生项目并复查岗位和席位代次，只发送固定 BIND 或 MAIL 通知。

```powershell
& .\tools\antigravity\antigravity-desktop-sidecar.ps1 -ConfigPath $cliConfigPath -MailRef $mailRef
```

两种方式均在原私有状态目录保留每个引用的一次提交记录。收到 `submitted_unverified` 后仍须核对原会话。若返回 `unknown` 或 `already_attempted`，在同一模式下附加 `-InspectAttempt` 查本地记录，再核对目标。`local_adapter_only` 只说明本地尝试情况。

### DSH Desktop 与 Web 插件

随包邮局插件面向 DSH 0.4.0-rc.1。Desktop 使用发行版自带的 `dsh.cmd` 在专用 `desktop` profile 内链接 `tools/dsh`，把 [Desktop 模板](tools/dsh/desktop-profile.patch.example.yml) 合并到该 profile 的 `cordis.patch.yml`。检查邮局程序、数据目录和逐一核准的原生会话，再重启该专用配置。Web 使用同版本 SDK 及受支持的 Node 版本，另建专用 Web profile 与私有补丁。命令和前置条件见 [DSH 插件说明](tools/dsh/README.md)。

```powershell
dsh web --host 127.0.0.1 --port 0 --no-open --patch "$dshPatch"
```

插件以原生会话绑定收件工具。发件时通过 `hjpost_whoami` 查本席 CLI 的程序、数据目录和席位文件路径，在该席独立进程调用 `hjpost send`。收件端用 `receive` 返回的 `ack_args` 签收，以 `public_ref` 查询。Desktop 与 Web 的证据分别记录。

### Claude Cage

用 [Cage 接入说明](tools/cage/README.md) 中的 `cage-cli` 打开独占共享通道。笼内运行校验过的 Linux guest，命令仍是 `hjpost send`。宿主凭据与数据库留在 Windows。工作台的定向提醒使用 `gui-cage`，传入已核对的终端和本次授权。CLI 模式下由邮局查待投记录。

```powershell
& $post --home "$homeDir" --operator gui-cage "$cageExe" "$workspace" "$nativeId" "$desktopTerminalId" "$requestId" --authorize "$scope" "$mailRef"
```

旧版已准备好挑战的专用管道如需单独验证提醒，由操作者核对既有共享 Claude Code 会话和工作台终端，再显式授权一次。以下在已初始化的同一工作区使用。`$cageRequest` 是受控 stdin 中的一行 JSON，只含邮局为目标准备的 `notice` 和确切 `final`。`$requestId` 使用本次请求独有的小写 UUID v4。

```powershell
$cageRequest | & $post --home "$homeDir" --operator gui-cage "$cageExe" "$workspace" "$nativeId" "$desktopTerminalId" "$requestId" --authorize
```

`accepted` 表示 Cage 已受理，`turn_observed` 表示观察到共享会话的轮次文本，`unknown` 表示结果仍待核对。该入口缺少厂商独立末答事项编号，返回 `record_eligible=false`。邮局实际签收另查 `receipt_source`。该路径用于 Cage 工作台，Claude Desktop 单独验收。

## 收发、补领与恢复

正文为单个 UTF-8 参数，最多 8192 字节。Windows PowerShell 5.1 可能改写正文中的嵌套双引号。带引号正文建议使用新版 PowerShell，或直接把正文作为独立 argv 参数传入。PowerShell 7.7 已实测通过。相同发件岗位和代次下，同键同内容返回原记录，改变收件岗位或正文会报冲突。发送端保存 `ref` 查询 `status`。普通收件使用通知中的私有 `delivery_ref`，不可用发送端 `ref` 替代。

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

## 八端证据范围

按宿主分别记录既有 GUI 起轮与邮件签收。反重力、DSH Desktop 和 Claude Cage 的新结果来自独立定向唤醒实验。新版 CLI 邮件签收待测，产品适配器也尚未全部完成端到端复验。

| 宿主 | 已有能力与证据 |
|---|---|
| Codex Desktop | G6 的两个既有专席通过统一 CLI 双向各发一封，目标各新增一轮，旁席零新增。两席都查到 `acknowledged` 和 `codex_turn`。测试席已归档。 |
| Antigravity App | G7 在一次 Sidecar 运行中受理两次外部请求，两个原会话各取得自己的标记。旧版双向 MCP 签收另计，独立原生末答事项仍待核。 |
| DSH Desktop | G7 同一原生宿主的两个既有会话各起一轮，各消费自己的一个标记，互不串台。旧版单向 `native_gui` 签收另计。 |
| WorkBuddy | CLI 配对与收件协议曾验证，尚无已验证的公开既有会话续写入口。 |
| Claude Desktop | 3P 尚未配置，指定网关下的桌面原生起轮与签收待测。 |
| ZCode | 本轮使用原版，未加额外扩展。桌面原生未通过，历史 CLI 双向收发另计。 |
| Grok | 桌面实测需要获准账号。云会话工具另计，本机既有会话未通过原生验收。 |
| Claude Cage | G7 两个工作台会话各新增一轮，旁席零新增。公开投影缺独立末答事项 ID。旧版的两个 MCP 回执与新 CLI 的跨进程试验另计。 |

V4 的 CLI 双向收发、MCP 拉取及 Cage 共享目录结果保留为各自通道的证据。详细验收条件见源码包内的 `BDD.md`。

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

找到 Python 3.9 或更新版本时，CTest 注册 V2 至 V5 回归套件并传入程序路径。宿主合成测试和真实部署验收分开。旧版升级测试需用 `HJPOST_TEST_V2_EXE` 指向旧版 0.2.0 程序，缺少时会跳过相应测试。验收场景请查源码包内的 `BDD.md`。

## 脱敏打包

在源码根目录打包。`--output-dir` 和 `--cage-guest` 都使用项目内相对路径。运行包需要已经核准的 Linux x86-64 musl 静态 guest，以及 CMake、Ninja 和 GCC。以下在 PowerShell 使用 `--offline`，依赖归档须提前缓存并校验。

```powershell
$guest = '<项目内核准的 Cage guest 相对路径>'
python -B tools/release.py --output-dir dist/0.5.1
python -B tools/release.py --runtime --offline --cage-guest "$guest" --output-dir dist/0.5.1
```

打包器按 `tools/public-files.txt` 筛选和扫描，输出两个 ZIP 及各自的 SHA-256 文件。运行包核对 guest 与对应源文件的固定摘要、静态 ELF 格式和随包 musl 版权声明。普通 `cc` 编译出的 guest 可供本地测试，发布只接受摘要吻合的构建。解压后可在运行包目录用 `Get-FileHash -Algorithm SHA256 -LiteralPath .\tools\cage\hjpost-cage-guest` 与同目录的 `.sha256` 文件核对。

只把允许公开的源码或运行包纳入交付。业务数据、会话 ID、运行日志、密钥和本机配置留在受保护目录。扫描或摘要校验失败时停止发布。项目使用与分发许可须由权利人另行明确。

## 历史实验

V1 的 `huaijin-post` 保留十会话合成路由与岗位交接实验。V2 的原生任命、邮件、定向队列和证据流程保留。V3 增加原收件端补领与内置 CLI。Windows 隔离实验曾验证桌面端与原生 TUI、内置 CLI 的双向收发，以及停服后补领。旧实验不代表其他平台或宿主已通过。
