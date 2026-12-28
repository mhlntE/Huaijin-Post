# Antigravity App 一次性提醒

在获准的 Antigravity App Sidecar 内，适配器从已初始化的怀瑾邮局专用 GUI 管道领取一条 BIND 或 MAIL 提醒，交给 App 提供的 agentapi。目标为操作者核对的现有原生会话。端口、会话文件和凭据无需作为适配器输入。 [Google Sidecars](https://antigravity.google/docs/sidecars/#agentapi)

1. 复制配置示例到私有目录。填写本机邮局程序、已初始化数据目录、授权项目、范围、已核对的原生会话 ID 和私有状态目录。项目使用邮局授权记录对应的项目名。
2. 从清单示例生成一个单次命令 Sidecar，替换程序脚本与私有配置的完整路径。维持 restart_policy 为 never，由 App 内授权操作者启用。两个示例中的每个尖括号占位值须先填实再运行。将私有配置、会话、结果和状态目录排除在发布包之外。
3. 检查运行的状态。submitted_unverified 代表 App 端调用返回成功，需继续确认原线程是否起轮并签收。empty 表示当前没有待提醒项。unavailable 表示官方 helper 缺失。unknown 表示调用结果不明。already_attempted 表示已有同引用尝试，须先核对原收件会话。protocol_error 表示邮局响应与约定不符。

提醒只传固定的 BIND 或 MAIL 和投递号。邮局正文由接收方经授权接口领取。适配器不签发完成轮次回执。业务执行另按原会话验证。

公开运行文件在 tools/antigravity/。从源码根执行以下命令复验。Windows 使用系统 PowerShell 与测试生成的合成进程，测试无需安装或运行 Antigravity。

    python -B tests/test_v5_antigravity.py -v
