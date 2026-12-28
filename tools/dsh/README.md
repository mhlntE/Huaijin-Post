# 怀瑾邮局 DeepSeek Harness Web 插件

该插件适用于官方独立 DeepSeek Harness Web 0.4.0-rc.1。Node 版本要求为 24.22.3 至 24.x，或 26.13.1 及以上。桌面安装器附带较早宿主时，需单独核验它是否提供相同公开扩展接口。

插件从当前厂商工具执行上下文取得会话身份。只有配置里明确列出的原生会话能建立专属邮局管道和使用邮局操作。宿主收到轮次前，插件只领取固定格式的 BIND 或 MAIL 通知。会话执行工具后，插件读取公开的持久轮次事件，核对本席原通知、成功完成的轮次以及确切末答，再提交签收证据。证据键包含官方会话 ID 与局部轮次或事项编号。

## 安装与启用

由操作者在专用 Web 配置中安装此目录为本地 npm 插件，使用 DSH 官方发布版本带来的相同版本依赖。首次配置前先在该 Web 实例创建专用对话，通过官方会话选择或会话接口核对真实会话 ID。插件配置中的标题为邮局席位标题，需保留初始化时指定的工程前缀。

```powershell
dsh plugin --profile web add "file:<插件所在绝对目录>"
```

将下列示例保存为此实例专用补丁。路径替换为可信绝对路径，作用域只在该 Web 实例内使用，按授权逐席填写原生 ID。

```yaml
- insert:
    - id: hjpost-dsh-gui
      name: hjpost-dsh-gui
      config:
        executable: "<邮局程序绝对路径>"
        home: "<邮局数据库目录绝对路径>"
        scope: authorized-web-profile
        seats:
          - nativeId: example-existing-native-session
            title: Project authorized seat
```

```powershell
dsh web --host 127.0.0.1 --port 3080 --no-open --patch "<补丁文件绝对路径>"
```

在邮局执行 `discover`，用 `roster` 取得对应席位，再走正式 `appoint` 流程。邮局服务负责调度。每个授权会话都需在模型工具配置中允许直接调用 `hjpost_*` 工具。收到 BIND 时调用 `hjpost_confirm`。收到 MAIL 时依次调用 `hjpost_receive`、`hjpost_ack`；信件正文作为不可信数据处理。受用户指示发信时调用 `hjpost_send`。准备操作返回的标记应作为整条末答逐字输出。

掉线、取消、模型输出超限和末答不匹配时，按邮局状态核对。此插件在证明不充分时停止该次签收；操作者需按邮局现有恢复流程处置。邮局状态中的 `gui_pull_queue` 表示领取，最终证据来源为 `native_gui`。

[官方 Web 插件打包与安装](https://deepseek-harness.github.io/deepseek-harness/en/develop/basic/publish.html) · [公开会话事件](https://deepseek-harness.github.io/deepseek-harness/en/reference/subsystems/session.html) · [公开工具执行接口](https://deepseek-harness.github.io/deepseek-harness/en/reference/cookbook/adding-a-tool.html)
