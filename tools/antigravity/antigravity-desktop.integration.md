# Antigravity App 单次提醒

在获准的 Antigravity App Sidecar 内，适配器从已初始化的怀瑾邮局专用 GUI 管道领取指定引用的 BIND 或 MAIL 提醒，交给 App 提供的 agentapi。操作者先核对现有原生会话和本次通知引用。 [Google Sidecars](https://antigravity.google/docs/sidecars/#agentapi)

1. 复制配置示例到私有目录。填写本机邮局程序、已初始化数据目录、授权项目、范围、原生会话 ID、私有状态目录和本次批准的 notice_ref。项目名须对应邮局授权记录，notice_ref 是通知里的 32 位小写十六进制引用。请保留新旧投递共用的同一状态目录。
2. 从清单示例生成一个单次命令 Sidecar，替换程序脚本和私有配置的绝对路径，保持 restart_policy 为 never。两个示例中的尖括号均须先填写。适配器仅领取批准的引用，若该引用当前不可领则返回 empty。请将私有配置、会话及状态记录排除在发布包之外。
3. 检查运行结果。submitted_unverified 表示 App 调用成功返回，unknown 表示调用结果不明。已经尝试的引用返回 already_attempted，须先核对原收件会话。unavailable 表示官方 helper 缺失，protocol_error 表示邮局响应与约定不符。

## 只读核对本地尝试

从运行包目录使用同一份私有配置查询记录。这一步只读状态文件，无需启动邮局或 App。

    powershell -NoProfile -File .\tools\antigravity\antigravity-desktop-sidecar.ps1 -ConfigPath <私有配置的绝对路径> -InspectAttempt

查询把证据标为 local_adapter_only。no_local_attempt 表示这个状态目录未留尝试记录。只有保留标记、缺少、损坏或与当前会话不匹配的结果都显示 unknown。submitted_unverified 需要从原收件会话确认真正起轮和取信。正式签收仍依据邮局中的实际回执来源，适配器的本地记录不能证明原生回执。结果不明时保留记录，避免重新提交。

通知只传固定的 BIND 或 MAIL 和已批准的引用。正文由接收方通过授权接口领取。

## 已配对的 CLI 会话

1. 在获批项目核对原生会话 ID。用官方 `agentapi get-conversation-metadata` 返回的 `projectId` 作为 `pair-cli antigravity-desktop` 的范围。每条原会话使用独立的私有席位文件和进程环境。拿不到精确会话或独立环境时，先停在待核对状态。
2. 从 `antigravity-cli.config.example.json` 生成私有配置。只需程序路径、数据目录、状态目录和项目 ID。不要在配置中放会话清单、邮件正文或凭据。
3. 发件席经授权后执行 `hjpost send <岗位> <幂等键> <正文>`。管理员或服务处理后，在官方单次 Sidecar 配置中给现有脚本传入 `-ConfigPath <私有配置> -MailRef <邮件号或任命号>`。保持 `restart_policy=never`。
4. 脚本以 `cli-notice` 解析当前队首，核对原生项目，再复核映射、岗位代次与席位代次。只给核准的目标提交一条固定 `HJPOST/1 MAIL <通知号>` 或 `HJPOST/1 BIND <通知号>`，不会代替收件人领取。映射改变、错项目、已领取或越序均停止。
5. 收件席用 `hjpost next <通知号>` 核对原提醒，执行 `confirm` 或 `receive`、`ack`。发件席用 `hjpost status <邮件号>` 核对 `acknowledged` 与 `cli_action`。另查原生目标起轮和旁席记录。`submitted_unverified` 表示请求已提交。
6. 结果不明时，以同一配置和同一 `-MailRef` 附加 `-InspectAttempt` 查看本地尝试。保留原状态目录，每个引用只提交一次。

## 从外部发起多次原生提醒

需同一 Windows 用户、同一份已核准的 CLI 私有配置和现有 Antigravity App Sidecar 入口。将清单的参数设为 `-ConfigPath <私有配置文件的绝对路径> -Standby`，保持 `restart_policy: never`，启用一次。App 的 Sidecar 日志显示 `standby_ready` 后，可从外部 PowerShell 逐次调用。

    powershell -NoProfile -File .\tools\antigravity\antigravity-desktop-sidecar.ps1 -ConfigPath <私有配置文件的绝对路径> -RequestRef <已批准的邮件号或任命号>

等待期间不会调用邮局或 App。命名管道仅允许当前用户在本机连接，入口由配置的项目和状态目录确定，每次请求只传入一个引用。脚本沿用单次模式的项目核对、岗位及席位代次复核和持久防重。输出只含匿名状态。多次请求复用同一入口，每个已尝试引用只提交一次。

默认待机十分钟，可在 Sidecar 参数中加 `-StandbySeconds <秒数>`。状态目录只允许一个待机实例，活动期间再次启动返回 `already_running`。过期时停止接受新请求。提交或管道结果不明时停止该次待机，不自动重试。用相同私有配置和状态目录重启时，原尝试记录继续生效。结果不明用 `-MailRef <引用> -InspectAttempt` 查本地记录，再核原收件会话。只有看到新回合才能确认原生提醒效果。

## 源码回归

从源码根执行。Windows 用系统 PowerShell 与测试生成的合成进程，无需安装或运行 Antigravity。

    python -B tests/test_v5_antigravity.py -v
    python -B tests/test_antigravity_standby.py -v
