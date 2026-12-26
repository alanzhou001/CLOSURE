# T17 受控宿主与 T19 工程试点

`backend/closure/host_pilot.py` 只处理随项目交付的公开单行 `mean.py` 修复。实验不读取用户仓库，不给宿主任何账号密钥，不接受用户指定的网络地址、运行命令、测试脚本或自动合并。授权、外部模型请求和本机宿主分别计量。

| 证据 | 可证明的范围 | 仍需另验的范围 |
| --- | --- | --- |
| `test_m2_hosts.py` | 补丁、协议、启动参数。在支持的 macOS 上另用专用原生替身实测沙箱、回环端口、信号和私有会话 | 安装的实际 CLI 和服务可用性 |
| `test_m2_host_pilot.py` | 独立测试库、真实本机 HTTP 桥、模拟宿主与模拟模型。另用本机原生替身走版本探测及账本 | 真实账户、真实费用、实机模型结果 |
| 获准的 `run_host` 回执 | 本次宿主版本、校验摘要、端到端输出、独立回归和分项用量 | 生产仓库写入、通用编码能力、其他模型或其他版本 |

Linux 未配置可证明的执行隔离。该平台测试验证拒绝启动、协议和模拟编排，不能据此声称验证了 macOS 沙箱。两个宿主须分别留证。缺少隔离、授权、可用账号或必要命令支持时不得签收对应实机项目。

## 可信调用入口

`run_host(k, actor, kind, executable, sha256, version, provider, *, probe_only=False, cancel_before_send=False) -> dict` 仅供本地受信任的操作入口调用。`actor` 必须是当前所有者。真实试验使用 `scripts/m2_live.py` 的 `version`、`cancel`、`host` 或 `engineering` 分支。调用方负责核实二进制来源、审批具体摘要、记录阶段结果，并保留实测差异与工作区前后状态。

1. 在独立实例启用 M2。检查当前策略已通过 `M2-03a`，系统未暂停、未处于恢复冻结、外部写入关闭。探测与调用前分别校验所有者、策略及系统代次。策略变更会使旧的检查结果失效。
2. 宿主许可使用 `purpose=isolated_diff`、`operations=[probe,call]` 与 `fields=[version,model,patch,test]`，`max_seconds` 至少为 10。不给宿主金额、API 凭据或真实登录状态。模型许可另需 `host` 操作和 `patch` 字段，宿主请求固定为 `providers.PATCH_PROMPT`。DeepSeek 收取该公开提示，OpenAI 仅收取固定的同源单行替换请求与严格 JSON 格式，见[协议桥](M2-Bridge.md)。启用前必须有可执行的模型收费上限及可用的 `k.settings.transport`。
3. `kind=codex` 只配 `provider=openai`。`kind=claude` 只配 `provider=deepseek`。Claude 的 `claude-sonnet-4-6` 是本地协议路由别名，实际模型记录在 `model` 中。协议和请求筛选见[本机桥说明](M2-Bridge.md)。
4. `executable` 必须为绝对路径的普通原生 Mach-O 文件，禁止符号链接、组或其他人可写、脚本和 PATH 查找。版本用纯数字三段式，可带受限发布后缀。传 `probe_only=True` 时不开监听、不调用模型。若把占位版 `0.0.0` 与真实版本比对，预期为 `version_mismatch`，只返回识别出的版本。确认批准的真实版本后才可显式再次运行。探测不自动放宽版本或摘要匹配。
5. 每个 CLI 的本机禁网探测与实际执行分开计数，两类各自受该宿主的 `max_calls` 限制。一次 `probe` 可依次启动 `--version` 和 `--help`，不消耗模型调用次数。执行另预留 `call`。模型提供商的所有请求共用该提供商的 `max_calls`，包括能力探测、工具测试、来自宿主的 `host` 操作和返回 HTTP 错误的请求。真正外发前，首次获准的桥接请求由 `gateway.perform` 预留模型名额及费用，再交 `Transport`。同一桥不能发送第二次。按操作分别记录 `usage`。未收到可靠回执时保留未知，禁止凭宿主退出推断上游未收费，也禁止自动重试。
6. `status=available` 仅说明离线版本及参数探测通过。`status=succeeded` 还要求桥完成、CLI 返回的 diff 与该次上游交付一致、独立测试通过、账本可读。`probe`、`execution`、`bridge` 与 `usage` 可单独核对。失败不返回补丁、原始错误、提示、环境、会话 ID、私有路径或凭据。应将未知结果留给网关核对。`repository_write=false` 描述本次接口的行为，仍应独立比较原仓库前后状态。

`cancel_before_send=True` 用于实机取消验收。宿主到达本机桥后，立即请求终止该进程组，禁止进入上游发送函数。只有确认进程退出、未调用模型、旧会话无法复用，才算通过这一分支。该分支不能与纯版本探测同时启用。

## 宿主隔离与兼容性

`HostAdapter` 在 `/private/tmp` 创建独占目录。按摘要复制固定版本的原生二进制，运行在只含授权文本副本的只读工作树。只有独立临时 HOME 和缓存目录可写，关闭后清理。工作树没有原库的 `.git`、用户配置、SSH agent 或父进程环境。macOS 由 `sandbox-exec` 先拒绝默认访问，再开放必要的运行库、受限路径和通过摘要校验的程序。禁止派生子进程。探测禁网，执行默认禁网。指定桥时只开放该回环 TCP 端口。缺少隔离器或当前系统不兼容时，拒绝降级为普通子进程。

- Codex 依照[非交互执行](https://developers.openai.com/codex/noninteractive/)、[CLI 参数](https://developers.openai.com/codex/cli/reference/)和[配置参考](https://developers.openai.com/codex/config-reference/)使用 `exec --json`、只读沙箱和空 `CODEX_HOME`，关闭 shell、图像查看与网页搜索。自定义 Responses provider 只指向本机桥，关闭内置请求重试。底层另支持明确授权且经独立核对的本机 Ollama 模式，采用 `--oss --local-provider ollama` 和固定回环端口。该选项不在 `run_host` 中开放，不能据地址推断服务免费或不会转发。
- Claude Code 依照[CLI 参数](https://code.claude.com/docs/en/cli-reference)、[非交互执行](https://code.claude.com/docs/en/headless)与[网关设置](https://code.claude.com/docs/en/llm-gateway)使用 `--print --bare --output-format json`、空工具列表、严格 MCP 配置及 `dontAsk`。一次性桥模式关闭会话持久化，拒绝多轮输出。[临时目录变量](https://code.claude.com/docs/en/env-vars) `CLAUDE_CODE_TMPDIR` 指向本次私有目录，避免写入系统共享临时目录。只传本机 `ANTHROPIC_BASE_URL` 与本次随机桥凭据。
- 两者均使用参数数组和标准输入。外部工具定义和宿主私有上下文不会转发给上游。外发前独立检查已预留的当前宿主调用。临时私有状态只存在于单个实例内。实际 CLI 可能因操作系统或版本差异无法启动，需保留具体失败类别。

### macOS 兼容边界

- 对带签名的 `CodexCLI.app`，只复制 SHA-256 匹配的主程序及相邻的 `Info.plist`、`embedded.provisionprofile`、`CodeResources` 和 `_CodeSignature/CodeResources` 四个固定签名文件。保留系统签名检查，不重签名。逐项拒绝符号链接、异常类型或可由其他用户写入的签名文件。沙箱不会开放原应用目录。
- Codex 执行时依照[官方 macOS 受管配置加载器](https://github.com/openai/codex/blob/main/codex-rs/config/src/loader/macos.rs)同步强制策略。只读许可限定为 `com.openai.codex` 偏好域、两个命名的 cfprefsd 服务及其系统与当前 UID 的变更计数器。只允许查询 `/etc` 入口的元数据。不开全局偏好、偏好写入或用户主目录。版本探测不开放此通道。若出现[受管策略同步失败](https://github.com/openai/codex/issues/66961)，需保留失败结果，不能跳过策略。
- 系统运行库只读，另开放只读的页大小兼容值及 ICU 数据。对有日期后缀的 Codex 模型，只有在回合开始前与指定模型名精确匹配的本地元数据缺失提示可被单独识别。桥仍必须核对模型及完整提示，上游返回的模型 ID 仍须与登记值相同。

## 底层适配器

`HostAdapter(config, authorize, *, active, verify)` 是同步上下文管理器，每次只允许一个操作。调用顺序为 `probe()`、`execute(job)`、按能力选择 `execute(job, resume=True)`，最后 `close()`。底层本身不授予任何网络权限或预算。仅受信任的网关可构造配置及回调。

| 接口 | 约束 |
| --- | --- |
| `HostConfig(kind, executable, sha256, version, model, account, revision, endpoint_port=None, provider="gateway", endpoint_nonce="", bridge_token="")` | `account` 是本地别名。监听端口由可信桥提供，一次性随机令牌不能替换为真实 API Key |
| `HostJob(prompt, files, grant, policy, inputs, timeout_seconds=30)` | `files` 为相对路径到 UTF-8 文本的映射。禁止绝对路径、隐藏目录、越级、大小写冲突及同文件冲突。上限 80 个文件、合计 512 KiB、提示 32 KiB。编辑行要求 LF |
| `authorize(operation, manifest)` | `probe`、`call` 或 `resume` 分别核验，只有返回 `None` 表示准许。摘要覆盖宿主、版本、二进制、账号、模型、端口、许可、策略、固定输入、文件与本次提示。回调自身必须限时 |
| `active()`、`cancel()` | 前者轮询当前授权。后者只请求停止，须看实际结果。终止进程组后核对退出，宽限后强制结束。退出无法证实或进程异常时保留 `unknown`。`cancelled` 和 `timeout` 不撤销已送达的模型请求 |
| `verify(files) -> str` | 独立可信的限时检查器只接收内存中的更改后副本。拒绝时抛异常。没有检查器时结果标明 `patch_only`，测试日志留空，不能通过试点 |
| `HostResult` | `calls` 对已启动的 CLI 执行或续用记 1，版本探测记 0。`seconds` 为授权窗口内进程累计秒数上取整，`elapsed_ms` 另含检查、终止和回收。模型 token 和金额以独立上游账本为准 |

成功探测有效期为 120 秒。续用必须仍在原实例，版本、摘要、模型、账号、配置代次、输入、文件、许可、策略和端点一致，并重新批准本轮提示。只认原宿主返回的私有会话 ID。失败后清除会话。真实单次桥固定 `resumable=false`，用户须为新任务重新取得许可。离线原生替身单独验证了可恢复模式的绑定与拒绝逻辑。

## 补丁与独立检查

宿主输出与错误流合计最多 256 KiB。拒绝非正常终止、非法 JSON、重复键、意外工具调用和多份回答。`apply_patch(files, patch)` 仅在内存中按路径、行号、原文与行数精确匹配统一差异。它不会执行 shell、Git、模型代码或模型自写的测试。试点进一步限制为 `mean.py` 单行修复，拒绝修改其他文件、插入元数据或额外注释。

回归用受限 AST 解释器，只接受固定函数从整除改为普通除法的语法树。五组独立预期覆盖正负分数、两版公开样本及零值。原始版本应失败两组，更新后须全部通过。保留 `diff`、本地 `test_log`、源文件与结果摘要。通用 Python 代码执行不在本次验收范围内。

## 离线回归

在项目根目录运行以下命令。数据库使用测试配置及每个用例独立 schema。macOS 需系统 C 编译器。测试只访问专用本机监听和测试数据库，绝不调用已安装的宿主或真实模型。

```sh
set -a
source .env.test
set +a
.venv/bin/python -m pytest -q tests/test_m2_hosts.py tests/test_m2_host_pilot.py tests/test_m2_bridge.py
```
