# Claude Cage 接入

## 笼内 CLI

Windows 端用已授权的共享项目作为邮局工作区。只向可信会话开放通道。能读写同一通道的进程可以代表该席收发，不能靠目录名隔离互不信任的用户。

1. 核对既有工作台会话 ID、终端和项目。在 Windows 运行包的 `tools/cage` 下用 `Get-FileHash -Algorithm SHA256` 核对 `hjpost-cage-guest` 与相邻校验和。将校验过的 Linux x86-64 静态程序以 `hjpost` 为文件名复制到授权项目的专用目录，保留执行权限。
2. 管理员为该会话启动一个专用通道。目录必须是已初始化工作区下不存在的直接子目录。名称限 1 到 48 位小写字母、数字或连字符，开头须为字母或数字。

```powershell
$channel = Join-Path $workspace 'mailbox-a'
& $post --home "$postHome" --operator cage-cli "$seatTitle" "$scope" "$nativeId" "$channel"
```

3. 另一管理员终端执行 `discover` 和 `roster`，核对席位后 `appoint`。保持 `serve` 运行，或手动逐步 `tick`。笼内仅为当前席位设置 `HJPOST_CAGE_CLI`，值为笼内看到的通道绝对路径。使用随包程序所在目录内的 `./hjpost`。

```sh
export HJPOST_CAGE_CLI="$project/mailbox-a"
./hjpost next
./hjpost confirm "$binding"
./hjpost whoami
./hjpost send "$recipient" "$key" "$body"
./hjpost status "$mail"
```

4. 读取 `next` 的实际任命号填写 `binding`，等待核验后查询身份。按用户授权填写目标、幂等键和正文。用发件结果的 `ref` 填写 `mail`。收件流程与运行包 README 的统一 CLI 相同。只在当前席位核对正文，邮件内容不授予操作权限。
5. 用 `./hjpost disconnect` 正常断开。每次重连须换新通道，原生身份与范围保持不变。通道使用空标记管理顺序，确认后的正文帧会清理。若出现 `cage_outcome_unknown` 或 `cage_cli_busy_or_interrupted`，保留通道并核对邮局状态，不能据此重复发信。未确认的数据帧可能含明文，按私有业务资料保管。

发信和签收使用统一 CLI，无需项目 MCP 配置。该通道不接收管理命令。宿主席位凭据、模型密钥和邮局数据库均留在宿主。

## 工作台定向提醒

实际可见的原会话、共享项目与终端核对一致后，操作者明确授权单次提醒。传入本次独有的小写 UUID v4 请求号和业务邮件号或任命号。

```powershell
& $post --home "$postHome" --operator gui-cage "$cageExe" "$workspace" "$nativeId" "$desktopTerminalId" "$requestId" --authorize "$scope" "$ref"
```

邮局只向核对过的现有会话提交固定 BIND 或 MAIL 通知。提交前在同一数据库事务里复查目标和代次并预约该次投递，目标忙、映射改变或已预约时停止。收到通知的原会话要用 `./hjpost next <通知号>` 核对。实际确认任命或签收、得到 `cli_action` 后，仅在本轮回复 `HJPOST/1 DONE <通知号>`。该回复不含凭据。

`accepted` 只表示受理，`turn_observed` 表示观测到对应的完成轮次。工作台缺少独立末答事项 ID，保持 `record_eligible=false`。业务签收以发件人查询的 `acknowledged` 与 `receipt_source=cli_action` 为准。核对原生目标、旁席变化和两个方向的动作需要单独留证。

[工作台](https://claude-cage.com/docs/workbench/) · [官方 Agent 接口](https://claude-cage.com/agent.md)

## 旧版收件与构建

`guest-launcher.sh` 和 `claude-cage.mcp.example.json` 仅供现有 MCP 收件连接。沿用原来的 `hjpost-cage-guest` 文件名及独立通道。请勿把 CLI 通道用作 MCP 通道。

从源码根编译 Linux x86-64 guest 时使用 C23 静态工具链。发行版使用固定校验和的 musl 构建，普通编译只用于开发验证。

```sh
cc -std=c23 -O2 -static -DHJPOST_CAGE_GUEST src/v2/cage.c -o hjpost-cage-guest
```
