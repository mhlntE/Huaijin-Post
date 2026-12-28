# 怀瑾邮局

怀瑾邮局是独立的早期实验原型，用于验证多会话识别、岗位授权与定向投递的边界。C23 核心在内存中维护会话、岗位代次和审计记录。宿主实验与岗位实验均需单独核验，项目尚未实现自动岗位管理，也不承诺所有平台兼容。

## 快速体验

运行包解压后，在解压目录即可运行探针和合成岗位实验，无需编译。以下为 Windows PowerShell 示例，工具需要 Python 3。

```powershell
python -B tools/codex_probe.py
1..10 | ForEach-Object { 'session-{0:00}' -f $_ } | & ./huaijin-post.exe duty-lab
```

非 Windows 运行包的程序名为 `huaijin-post`。探针默认只检查本机 CLI 能力，不发送消息。岗位实验使用合成标识，输出一份 JSON。

## 源码构建

源码包需要支持 C23 的 GCC、CMake、Ninja 和 Python 3。在源码根目录执行

```sh
cmake -S . -B .local/build -G Ninja -DCMAKE_C_COMPILER=gcc -DCMAKE_BUILD_TYPE=Release
cmake --build .local/build
ctest --test-dir .local/build --output-on-failure
python -B -m unittest discover -s tests -p "test_*.py"
```

Windows GCC 16.2.0 已在中文项目路径、含中文和空格的构建目录及中文临时目录中通过上述构建和 6 项 CTest。其他工具链与平台仍需验证。已有失败的 CMake 缓存可换用新的构建目录。

## 合成实验

`huaijin-post thread-lab [1..10]` 从标准输入读取十行互异的 ASCII 标识，参数为目标序号，默认 1。标识长 1 至 127 字节，首位为字母或数字，其余可使用字母、数字和 `._:-`。输入不合规时程序向标准错误报告并以非零状态退出。

```powershell
1..10 | ForEach-Object { "example-$_" } | & ./.local/build/huaijin-post.exe thread-lab 3
1..10 | ForEach-Object { 'session-{0:00}' -f $_ } | & ./.local/build/huaijin-post.exe duty-lab
```

源码构建后的其他系统可使用 `.local/build/huaijin-post`。岗位实验中 01 为总指挥，02 为工程指挥，03 至 08 各有工单，09 和 10 初始待授权。实验将 01 的岗位交接给 10，验证越权、旧代次操作及其重放被拒绝，并保留审计记录。这里的重放指交接后再次提交旧代次操作。这里的任命均为合成任命。

核心以平台、账号域、宿主和会话标识共同识别目标。发现后须有可信证据确认，分叉不继承岗位。入箱、唤醒、签收和办结须分别核验。邮件正文是不受信任的数据，即使宿主记录为 `userMessage`，接收端也须独立验证授权与来源。

## Codex 宿主探针

```powershell
python -B tools/codex_probe.py
```

探针默认只调用 `--version` 和 `queue --help`。CLI 查找顺序为 `--codex`、`HJPOST_CODEX`、PATH。前三者均未选中时，Windows 可依据当前用户已签名的官方 Codex Appx 包元数据查找 CLI。显式配置无效、已选 CLI 异常或 Appx 结果不唯一时会报错。

真实投递须由操作者先核准目标隔离测试会话的精确 ID，再显式指定 `--send-test`。仅在完成授权后运行

```powershell
$testThread = Read-Host '已核准的测试会话 UUID'
$nonce = Read-Host '测试标记'
python -B tools/codex_probe.py --send-test --thread "$testThread" --nonce "$nonce"
```

会话标识须为小写规范 UUID，测试标记须为 8 至 16 位大写 ASCII 字母或数字。探针只提交一次固定测试消息，不读取对话、不自动重试。受理回执不能证明唤醒、签收或办结。官方命令说明见 [Codex 文档](https://learn.chatgpt.com/docs/developer-commands?surface=cli#codex-queue)。

## 只读实验会话清单

经授权创建十个标题符合 `HJLab-DEMO1234-` 前缀、尾号为 01 至 10 的测试会话后，可用本机 Codex App Server 的只读索引核对清单。工作区须使用绝对路径，前缀标记须为自选的 6 至 16 位大写英文字母或数字。

```powershell
$workspace = '<已授权测试工作区的绝对路径>'
python -B -I tools/codex_roster.py --workspace "$workspace" --prefix HJLab-DEMO1234-
```

需要 Codex CLI 0.178.0 或更新版本。默认只输出匿名摘要，限定当前账号、精确工作区和测试前缀，要求十个席位完整且唯一。清单不请求轮次、不输出预览、不授岗、不投递，也不保存标识。标题仅用于定位，不能作为授权依据。操作者核准测试标识后，可在本机将其直接传入岗位实验

```powershell
python -B -I tools/codex_roster.py --workspace "$workspace" --prefix HJLab-DEMO1234- --emit-ids | & ./.local/build/huaijin-post.exe duty-lab
```

使用运行包时将程序路径改为 `./huaijin-post.exe`。此管道和实验输出可能包含测试标识，请留在本机。经授权可在清单命令末尾添加 `--verify-fork` 查询 09 的元数据，不能与 `--emit-ids` 同用。查询使用 `thread/read` 且 `includeTurns=false`。摘要中 `fork_09_from_01` 的 true、false 和 unknown 分别表示来自 01、来自其他会话和缺少证据。索引中的 `vscode` 是接口来源字段，GUI 创建结果须另行核对。分叉关系也不能代替岗位授权。

## 隔离实验记录

Windows 11 桌面端 26.1218.6710.0 上共做五次定向实验，其中两次使用本项目探针。独立 npm Codex CLI 0.178.0 和桌面包自带 CLI 0.180.0-alpha.5.1 的 `codex queue` 均有成功记录。忙碌会话先完成原轮。合成任命中 01 交接给 10 后，只有目标 10 收到回执请求并回复。五次均以宿主线程与完成事件核验，45 次对照均无新增轮次。桌面队列输入记录为 `userMessage`，不能直接视为用户命令。

一次 GUI 分叉实验的列表未回填来源，`includeTurns=false` 的元数据查询确认 09 的 `forkedFromId` 指向 01，而 `sessionId` 不同。独立 CLI 的受控临时 App Server 实验通过同线程 `turn/start.toolOutput` 得到准确回复，记录保持为 `functionCallOutput`。以上均为当次合成隔离实验结果，未做屏幕像素级验证。源码包的完整验收场景见 [BDD.md](BDD.md)。

## 发布

```sh
python -B tools/release.py
python -B tools/release.py --runtime
```

两条命令分别在 `dist` 生成源码包和运行包，并附 SHA-256 摘要。源码包包含公开清单中的源码、测试、工具和文档。运行包包含程序、README、探针和清单工具。运行包由扫描后的源码使用 GCC 重新编译，需将 GCC 加入 PATH。发布工具扫描最终产物，检查失败时拒绝发布。请勿将私信、账册、日志、密钥或本机配置加入清单。公开使用与分发许可须由权利人另行明确。
