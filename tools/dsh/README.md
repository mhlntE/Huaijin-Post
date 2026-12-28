# 怀瑾邮局 DeepSeek Harness 插件

该插件适用于官方 DeepSeek Harness 0.4.0-rc.1 的原生 Desktop 与独立 Web。Web 所需 Node 版本为 24.22.3 至 24.x，或 26.13.1 及以上。Desktop 使用该发行版随包提供的运行时和插件管理命令。早期 Desktop 版本需核验公开扩展接口的兼容性。

插件从当前厂商工具执行上下文取得会话身份。只有配置里明确列出的原生会话能建立专属邮局管道和使用邮局操作。宿主收到轮次前，插件只领取固定格式的 BIND 或 MAIL 通知。会话执行工具后，插件读取公开的持久轮次事件，核对本席原通知、成功完成的轮次以及确切末答，再提交签收证据。证据键包含官方会话 ID 与局部轮次或事项编号。

## Web 安装与启用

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

## 原生 Desktop 安装与启用

启动官方 Desktop，初始化专用 `desktop` 配置。试验实例可指定独立 `DSH_HOME` 和 Electron 用户数据目录。首次初始化后，从应用菜单完全退出，再使用这份安装所附的 `resources/runtime/cli/bin/dsh.cmd`。以下命令把插件目录链接进这份 Desktop 配置。

```powershell
& '<本次 Desktop 安装的 dsh.cmd 绝对路径>' plugin --profile desktop add 'link:<邮局 tools/dsh 绝对目录>' --offline --ignore-scripts
```

用 [Desktop 配置示例](desktop-profile.patch.example.yml) 为这份配置的 `$DSH_HOME/profiles/desktop/cordis.patch.yml` 添加插件行。用真实邮局程序和已初始化的邮局数据目录替换示例路径。为每个授权会话从 Desktop 会话菜单复制原生 ID，逐席填入独立的 ID。保存后重新打开同一原生 Desktop 配置。选择支持直接工具调用的标准模式。小上下文模型需要在正在使用的预设内核对压缩策略预留与模型服务实际容量。[官方桌面插件管理](https://github.com/deepseek-ai/deepseek-harness/blob/dsh-v0.4.0-rc.1/apps/desktop/README.md#bundled-command-runtime)

## 收发与核验

在邮局执行 `discover`，用 `roster` 取得对应席位，再走正式 `appoint` 流程。邮局服务负责调度。每个授权会话都需在模型工具配置中允许直接调用 `hjpost_*` 工具。收到 BIND 时调用一次 `hjpost_confirm({})`。

收到 MAIL 时先调用一次 `hjpost_receive({})`，成功后在同一轮调用一次 `hjpost_ack({})`。适配器先核对当前原生席位、原通知和轮次，再从该轮唯一有效的通知补齐引用。旧调用方可以传 `ref`，显式传入时必须与原通知完全一致。工具报错即结束当前处理，保留邮局状态供核对。信件正文属于不可信数据。`public_ref` 是业务公号，用于 `hjpost_status`，并与兼容字段 `ref` 相同。`delivery_ref` 和兼容的 `ack_args` 保留原 MAIL 的投递引用。

发件由原生会话执行统一 CLI。`hjpost_whoami` 返回本席的 `cli.executable`、`cli.home` 和 `cli.seat_file`。只把后两项作为本次子进程的 `HJPOST_HOME` 与 `HJPOST_SEAT_FILE`，用第一项作为可执行文件，分别传入 `send`、收件岗位、幂等键与原文。不要将这些变量设为全局环境或将文件内容贴进对话。当前会话不能运行命令时，保留待发状态。

收件、签收与绑定仍核对原生轮次。准备操作返回的标记应作为整条末答逐字输出。`send_source=cli_action` 与 `receipt_source=native_gui` 可分别核对。

掉线、取消、模型输出超限和末答不匹配时，按邮局状态核对。此插件在证明不充分时停止该次签收。操作者需按邮局现有恢复流程处置。邮局状态中的 `gui_pull_queue` 表示领取，最终证据来源为 `native_gui`。

[官方 Web 插件打包与安装](https://deepseek-harness.github.io/deepseek-harness/en/develop/basic/publish.html) · [公开会话事件](https://deepseek-harness.github.io/deepseek-harness/en/reference/subsystems/session.html) · [公开工具执行接口](https://deepseek-harness.github.io/deepseek-harness/en/reference/cookbook/adding-a-tool.html)
