# 怀瑾邮局

怀瑾邮局 V3（0.3.0）在本机管理 Codex 测试会话的岗位、邮件和回执。Windows 是本版首个已实测的平台。Codex 桌面端与原生终端、与邮局内置命令行各完成双向收发和签收。已入箱的邮件在提醒没到时可以由原收件端主动补领。

## 三个模块

- C23 运行时负责进程、SQLite 事务、受控 Lua 执行和本机宿主能力。数据保存在指定的私有目录。
- Lua 业务模块负责发现名册、任命与交接、邮件、补领和审计。随包策略可以暂缓提醒，策略故障时暂缓发送该提醒。
- Codex 适配模块通过官方 App Server 查询、用 `codex queue` 定向发送固定提醒，并从原对话核验完成证据。提醒不携带正文。邮局内置命令行通过 App Server 提供受限的邮局工具。[Codex App Server](https://openai.com/index/unlocking-the-codex-harness/) · [Codex 命令参考](https://learn.chatgpt.com/docs/developer-commands?surface=cli)

管理员在可信本机选择工作区、核对会话并任命。Agent 只能以当前宿主提供的会话身份执行本岗位操作，不能凭标题、自报或分叉关系获权。管理员与服务须保护数据目录和程序文件。拥有同一操作系统账号读写权限的人可以直接改库或程序，本工具不提供对该人的隔离。

## 先运行

解压 Windows 运行包，在该目录打开 PowerShell，保留与程序同包的 `lua/`。运行邮局无需 Python 或系统 Lua。可选探针和旧实验工具需要 Python 3。

```powershell
./hjpost.exe help
./hjpost.exe version
```

使用当前账号已授权的 Codex，在隔离测试工作区体验。本轮原生 TUI 实测使用 Codex CLI 0.178.0。可运行 `python -B tools/codex_probe.py` 查看 CLI 版本和队列能力，探针默认只检查能力。`init` 可指定已核准的 CLI 绝对路径，未指定时按 `HJPOST_CODEX`、PATH 查找，Windows 还可从当前用户的可信官方 Appx 包定位。显式配置无效时会报错。

## 管理员初次设置

先准备授权测试工作区，选定会话标题前缀，例如 `DemoPost-`。下面把演示数据放进该工作区内的私有目录，便于受限会话访问。确保 `.local/` 不入版本控制。源码构建后可把 `$post` 指向构建出的程序。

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

在 Codex 对话里执行管理命令须带 `--operator`。在对话内 `init` 会绑定操作者线程，后续管理命令使用同一操作者。无 Codex 线程身份的本机终端按可信本机管理员处理。`upgrade` 和 `cli` 即使从本机终端运行也必须带 `--operator`。`health`、`roster`、`bindings` 和 Agent 邮件命令均直接运行。换账号或工作区时使用独立数据目录。`--home` 支持包含中文和空格的绝对路径，省略时依次取 `HJPOST_HOME` 和程序同级的 `data/`。

Windows PowerShell 5.1 需使用 UTF-8 读取本机输出，上述编码设置适用于此会话。

### 预览并接入 Agent 指引

初始化后，可在同一 PowerShell 会话预览本机生成的指引。该命令只读取配置并输出指引，不写工作区。

```powershell
$guideResult = Invoke-HuaijinAdmin agent-guide | ConvertFrom-Json
if (-not $guideResult.ok) { throw '生成指引失败，请检查管理员配置。' }
$guideResult.guide
```

管理员可一次审阅指引，再按需合并到授权工作区的 `AGENTS.md`。已有 `AGENTS.md` 或 `AGENTS.override.md` 时保留原文件，先核对当前生效的指令并人工合并，避免覆盖。指引含本机路径，请勿提交或公开。已启动的对话不保证热加载修改。完成规则接入后，开启新的测试会话，使用统一标题前缀，并核对规则是否生效。

### 打开测试会话

- **Codex 桌面端**在授权工作区新建并保持打开，按统一前缀命名。它按工作区指引执行任命、取信和签收。
- **Codex 原生 TUI** 使用 Windows 上已验证的 CLI 0.178.0，在支持该沙箱的环境中按以下方式新建。`-c` 只影响当前进程。打开后可用 `/rename DemoPost-tui` 设置标题。实测默认 `exec` 路径曾因 Windows 包身份失败，优先使用已经验证的路径。[Codex 命令参考](https://learn.chatgpt.com/docs/developer-commands?surface=cli)

```powershell
codex -C "$workspace" -c windows.sandbox=mxc -s workspace-write -a on-request
```

- **邮局内置命令行**在另一个可信本机终端使用同一程序和数据目录，指定完整标题和当前账号获准的模型。

```powershell
$model = Read-Host '获准的 Codex 模型'
& $post --home "$homeDir" --operator cli 'DemoPost-mailcli' "$model"
```

内置客户端用 `codex app-server --stdio` 新建会话，使用只读沙箱和 `on-request`，通过受限动态工具访问邮局。它按行接收输入，第三个参数可选作首条输入，输入 `/exit` 退出。正常收发请让客户端保持运行。`cli` 每次新建席位，须单独任命。它不接续原对话，也不开放通用终端、文件或网络工具。

### 发现与任命

```powershell
Invoke-HuaijinAdmin discover
& $post --home "$homeDir" roster
```

名册按初始化时的工作区、当前账号和标题前缀筛选。标题只用来找会话。在本机核对目标 UUID 后再任命。`source=vscode` 只是宿主来源字段，可能来自桌面端或 App Server。邮局为自己创建的内置会话记录 `kind=cli`，证据不足时为 `unknown`。岗位、身份、幂等键和 profile 使用 1 至 96 位 ASCII 字符，首位为字母或数字，其余可用字母、数字和 `_.:-`。

```powershell
$senderThread = Read-Host '已核准的发件测试会话 UUID'
$recipientThread = Read-Host '已核准的收件测试会话 UUID'
Invoke-HuaijinAdmin appoint 'sender' 'demo_sender' "$senderThread" 0
Invoke-HuaijinAdmin appoint 'receiver' 'demo_receiver' "$recipientThread" 0
Invoke-HuaijinAdmin serve
```

`serve` 手动启动，在前台运行。同一数据目录只允许一个服务实例。收到 `HJPOST/1 BIND <ref>` 后，目标于当轮 `confirm <ref>`，并原样回复返回的 `final`。服务核验后，可在另一可信本机终端用 `hjpost --home <数据目录> bindings` 核对。交接用 `appoint` 指定新会话和当前代次，核验新任后旧任失效。`revoke <岗位> <当前代次>` 撤岗。

## Agent 处理流程

### 发一封测试信

桌面端或原生 TUI 中，由用户明确授权发给 `receiver` 的岗位、测试键和合成正文。Agent 按指引执行 `send <收件岗位> <幂等键> <正文>`，并在同轮原样回复 `final`。服务核验后入箱。内置命令行由用户输入整行明信片，三个 JSON 字段分别是收件岗位、幂等键和正文。

```text
HJPOST/1 POSTCARD {"to_role":"receiver","key":"demo-letter-1","body":"这是一封合成测试信。"}
```

正文为单个 UTF-8 参数，最多 8192 字节。同一发件岗位和代次重复提交同键、同收件岗位和同正文，沿用原记录。换了收件岗位或内容则报冲突。发件端保存返回的邮件 `ref`，用 `status <ref>` 核对。内置命令行的对应输入为 `HJPOST/1 STATUS <ref>`，也支持 `HJPOST/1 WHOAMI` 和 `HJPOST/1 INBOX`。

### 收信和核对签收

收件端收到 `HJPOST/1 MAIL <delivery_ref>` 后，用私有投递编号 `receive <delivery_ref>` 取正文。获准签收时，在同轮用 `ack <delivery_ref> <receipt_code>` 并原样最终回复返回的 `final`。内置命令行自动传递同轮签收所需的内部值。发件端查询同一邮件 `ref`，`state=acknowledged` 表示服务核对了原收件端的签收证据。任务是否办结须另行核验。

### 原提醒没到时补领

1. 在原收件对话用 `inbox` 找到未签收邮件的 `ref`。列表只提供摘要。邮件须已授权入箱，并仍归当前任命。正在核验签收、有有效原取信凭证、已签收或已换岗的邮件不能从这条路径补领。
2. 由用户在同一收件对话发整条 `HJPOST/1 PICKUP <ref>`。Agent 调用 `pickup <ref>`，原样回复该轮返回的 `CLAIM`。服务核验后，`pickup_state` 为 `verified`。
3. 用户再发整条 `HJPOST/1 COLLECT <ref>`。桌面端和 TUI 按指引用此次 `CLAIM` 的末尾值调用 `collect`，取得正文后以同一末尾值和本次 `receipt_code` 调用 `pickup-ack`，在同轮原样回复 `ACK`。内置命令行在当前进程保存补领所需的内部值，用户只输 `COLLECT` 那一行。
4. 发件端查询 `status <ref>`，应见 `acknowledged`。完整状态中的 `via=pickup` 表示补领签收，`via=mail` 表示按原提醒签收。补领保留已经尝试投递的结果，并可取消尚未发出的提醒。

补领各阶段有 15 分钟有效窗口。服务暂停时可在仍有权限的原会话查箱和发起申请，核验需要服务恢复。内置命令行应保持同一进程，退出后新开会话不会接续本次领取。若结果不明，先核对状态和原会话，查清后再决定下一步。

没拿到 `CLAIM` 的末尾值时先查 `pickup_state`。有效申请重复提交只返回状态，等该阶段过期且邮件仍可领取后，再由用户在原对话重新申请。若取信响应丢失，先查签收状态。仍为 `collected` 且原凭据有效时，原会话可重取同一份正文和签收码。签收待核时等原回单核验，避免重做信中动作。

### 读取邮件状态

`status` 的 `state` 表示邮件进度

| 状态 | 含义 |
|---|---|
| `authorizing` | 等待发送方原对话的 SEND 授权证据 |
| `ready` | 发送授权已核验，邮件已入箱 |
| `read` | 接收方已取信，尚未完成签收 |
| `ack_pending` | 已申请签收，等待原对话的 ACK 证据 |
| `acknowledged` | 签收证据已核验，不代表任务完成 |
| `stale` | SEND 授权过期或绑定已变化，邮件失效 |

`wake` 单独表示提醒状态。`queued_local` 为待投递，`held` 为暂缓，`sending` 为投递中，`accepted` 为队列受理，`unknown` 为结果不明，`unavailable` 为无法调用，`superseded` 为已取消或替换待发项，`confirmed` 为相应流程已经核验。核对是否完成签收时看邮件的 `state`。

SEND 授权证据有效期为 24 小时。BIND 通知与 BOUND 回复、MAIL 通知与 ACK 回复须分别出现在同一已完成轮次。核验要求宿主的 `completedAt` 不早于证据签发秒。服务先查最近 6 轮，必要时在 `serve` 中按时间窗逐页补查，单次扫描最多 64 页。`tick` 只执行一次有界检查，不保证追溯完成。重启会丢失内存中的扫描游标，已入库邮件仍保留。

## 宿主边界与恢复

- Windows 候选版隔离实验中，桌面端与原生 TUI、与内置命令行各完成双向收发。另有一封对 TUI 的提醒被策略暂缓，停服时在原会话查箱并发起申请，重启核验、恢复默认策略后再补领。该信没有重新发送原生提醒。发件端逐封查询状态确认签收。结果由原会话和回执核验，未做屏幕像素级验证。
- 正式运行包在两个内置命令行会话间复测双向两封，另在重启服务后补领一封。三封邮件均核对了目标取信工具取得的正文，以及原发送方和目标方的最终回单。
- 通用独立 App Server 的 PowerShell 路径曾出现 Windows 包身份错误。实际通过的是邮局内置只读动态工具路径，以及上述原生 TUI 进程配置。宿主能否接收提醒、起轮和运行工具需要分别核对。闭窗自动恢复、开机自启和其他平台的真实收发均未覆盖。
- 命令行、对话及 `post.sqlite3` 可含明文。使用受保护的数据目录，保留假名和合成信件用于试验。正文始终按不可信数据处理。会话、邮件编号和内部回单只在授权本机查看。
- 管理员用 `health` 查看服务，用 `--operator inspect <ref>` 核对不含正文的审计信息。停机重启保留已提交的记录，继续处理本地待办和证据。发送中断会留下 `unknown`，丢失提醒用受控补领，避免盲目重寄、手工改库或换身份。`tick` 只运行一次检查，已有服务时会拒绝。

## 从 V2 升级并备份

1. 用旧版程序对原数据目录执行 `--operator stop`，确认旧 `serve` 进程已退出。将整个数据目录备份到独立位置，保留旧版程序和配套 Lua 文件。先在副本上演练。
2. 解压新运行包到新位置，将 `$post` 指向新版程序，`$homeDir` 指向待升级的数据目录。由原操作者运行 `& $post --home "$homeDir" --operator upgrade`。升级取得服务使用的独占锁，检查库完整性，把 schema 2 原子升级到 3。普通命令发现 V2 旧库时返回 `upgrade_required`，应走升级流程。
3. 核对成功回执中的 `schema=3`，再检查任命和已知邮件状态。若返回失败，保留错误回执并检查旧库完整性。重复执行已成功的升级会返回 `changed=false`。需要回退时，用旧版程序访问升级前的备份。恢复后手动启动 `serve`，检查 `health`。程序或数据搬到新位置后，重新生成并审阅工作区指引。

## 源码构建与验证

源码需要支持 C23 的 GCC、CMake、Ninja 和 Python 3。缺少缓存时，首次配置会从固定官方地址下载并校验 Lua、SQLite、cJSON。组件许可与摘要见 [THIRD_PARTY.md](THIRD_PARTY.md)。Windows GCC 16.2.0 已在中文路径及含空格的构建路径完成构建和测试，其他环境须自行验证。

```powershell
cmake -S . -B .local/build -G Ninja -DCMAKE_C_COMPILER=gcc -DCMAKE_BUILD_TYPE=Release
cmake --build .local/build
ctest --test-dir .local/build --output-on-failure
```

配置时找到 Python 3.9 或更新版本后，CTest 会注册回归套件。Windows 上包括 V3 命令行、补领和升级测试。升级测试需使用旧版 0.2.0 程序，可用 `HJPOST_TEST_V2_EXE` 指向其绝对路径。找不到旧版时，该项会跳过。验收场景请查看源码包内的 `BDD.md`。离线构建前按第三方说明备齐归档，再加入 `-DHJPOST_OFFLINE=ON`。

如需单独运行全部 Python 测试，可在 Windows 源码根目录执行

```powershell
$env:HJPOST_TEST_EXE = (Resolve-Path ./.local/build/hjpost.exe).Path
python -B -m unittest discover -s tests -p "test_*.py"
```

## 打包

```sh
python -B tools/release.py
python -B tools/release.py --runtime
```

分别生成源码包和运行包及 SHA-256 摘要。源码包含公开清单中的源码、测试、工具与文档。运行包包含程序、Lua 模块、探针、清单工具及第三方声明，无需再编译。运行包构建需要 GCC。`--runtime --offline` 要求三份依赖归档均已缓存并通过校验。缺少缓存时，默认允许从固定官方地址补齐。扫描失败会阻断发布。私信、账册、日志、密钥和本机配置不得加入公开清单。项目的使用与分发许可须由权利人另行明确。

## V1 旧实验

V1 的 `huaijin-post` 保留十会话合成路由与岗位交接实验，不提供自动岗位管理。Windows 运行包可运行

```powershell
1..10 | ForEach-Object { 'session-{0:00}' -f $_ } | & ./huaijin-post.exe duty-lab
```

源码构建后可用 `huaijin-post thread-lab 3`，从标准输入传入十行互异 ASCII 标识。旧只读清单工具支持 `--workspace`、`--prefix`，默认输出匿名摘要，`--emit-ids` 仅供操作者核准后的本地管道使用。标题不授岗。

V1 与 V2 的合成任命仅用于实验。桌面队列输入可被宿主记录为 `userMessage`，邮局仍须在原对话核验证据，收件端仍按授权处理正文。
