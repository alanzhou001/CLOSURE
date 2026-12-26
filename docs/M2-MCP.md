# T18 受控 MCP 接入

| 验收范围 | 入口 | 证据边界 |
| --- | --- | --- |
| 离线传输与模拟写入 | `tests/test_m2_mcp.py` | 独立 stdio 替身、测试数据库、独立模拟接收方。覆盖异常及恢复。 |
| 实际只读 | Kernel 计量网关 → `mcp_adapter.read` → `mcp_reader.py` | 需先过 T16、T17 并获本次调用授权。以实际网关记录、调用摘要和回传数值为准。离线用例不提供实机证据。 |
| 实际外部写入 | 关闭 | 未验证。需要另一份授权、实现和验收。 |

## 固定协议和输入

客户端只连接随项目交付的 Python 标准库程序 `backend/closure/mcp_reader.py`。按 [MCP 生命周期](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) 使用 `initialize` 和 `notifications/initialized`，固定协议 `2025-11-25`、服务名 `closure-m1-reader`、版本 `1.0.0`。按 [stdio 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 以每行一个 UTF-8 JSON-RPC 2.0 对象交互，无 HTTP 监听。每次新进程仅给 `LANG=C` 和 `LC_ALL=C`，工作目录为根目录，使用 `-I -S -B -u`，不经 shell，不传入父进程秘密、数据库连接或项目私有文件。此处信任已安装的解释器和项目源码。环境精简不等于操作系统沙箱，禁止替换为可配置的第三方程序。

按 [MCP 工具协议](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) 列举工具，最多 4 页、32 项、每帧 65,536 字节。重名、游标重复、列表变化、反向请求、重复键、错配 ID、超长帧、EOF 都会停止。只取固定名称 `verify_csv`，完整描述按 JCS 编码取 SHA-256，必须为 `378f19d4337fd39630ae17a11ad049f288cc35d7eb8e668fba72ef7a88f7e2c1`。不跟随远端 schema 引用，不按工具描述、提示或只读注解扩权。服务升级应独立审查代码、描述、输入、输出后再改固定值和测试。

唯一参数为 `{"edition":"v1"}` 或 `{"edition":"v2"}`。服务从项目根目录逐级打开固定目录与文件，拒绝符号链接，只读不大于 4 KiB 的普通文件。原始字节须与固定 SHA-256 一致，随后计算列 x 的计数、总和与平均数。客户端交叉核对 `structuredContent`、文本 JSON 和 [已知样本结果](../examples/m1-reproduction/oracle.json)，v1 对应 4、20、5.0，v2 对应 4、24、6.0。服务没有动态路径、网络、回调或写工具。

## 计量、失败与取消

1. `prepare(edition)` 生成 `protocol, server, tool, tool_digest, arguments, plan_digest`，不启动进程。最后一项为其余字段的 JCS SHA-256。调用者必须把这个值与本次授权和用量预留绑定。
2. `read(plan, authorize=check, timeout=5, cancelled=stop)` 同步执行一次。网关应在 `check("probe", plan)` 校验探测许可，在 `check("call", plan)` 再核授权、暂停、预算和冻结摘要。成功返回 None，拒绝时抛异常。禁止将回调交给模型或用无条件成功回调运行实机。两次检查前后都校验计划。等待授权时出现未请求的服务端消息也会拒发。
3. 成功返回版次、原始摘要、数值与协议、工具、计划摘要。异常 `MCPError.code` 仅含本地分类码，`sent` 指 `tools/call` 是否已写入管道，不能证明是否收到结果。平台需独立记录探测与实际调用，禁止自动重试和把未知用量记成零。
4. 超时或主动取消时，对已发出的列举和调用发送含原始 ID 的 [取消通知](https://modelcontextprotocol.io/specification/2025-11-25/basic/utilities/cancellation)。初始化阶段只关闭管道。服务为同步只读计算，已完成的请求无需回滚。关闭 stdin 后给进程 200 毫秒退出，逾期清理进程组并回收。调用者的授权回调自身须有超时。

## 模拟写入

`request_copy` 是进程内模拟 MCP 端点，接收 `tools/call`。仅允许 `simulator.copy` 和契约 `SimulatedAction`。可信调用方分开传递当前 Run、fence、逻辑槽及原始 params 的冻结摘要。请求只能生成待批记录。对外返回审批 ID 与 pending。真正核准依据为 Kernel 冻结的完整审批对象，客户端摘要没有发送权限。

后续沿用 `effects.propose → approval.resolve → dispatch Run → effects.dispatch`，独立模拟接收方持有回执。撤权在消费前阻止发送。相同意图不能重放。丢失回执先核对独立证据，费用缺口单独保留。已证实未发生的操作须重新审批。通过测试专用数据库运行以下离线回归，测试替身只记录方法顺序，不启动实际 reader。

```sh
set -a
source .env.test
set +a
.venv/bin/python -m pytest -q tests/test_m2_mcp.py
```

## Kernel 组合与审计

`mcp_pilot.run_reader(k, actor, edition)` 是所有者验收入口，只接受公开版次。进程启动前和真正发送前分别校验当前 O 会话、T16 与 T17 最新记录、整份授权策略指纹、M2 开关、暂停、恢复冻结状态与到期时间。阶段记录只允许 K 生成。对 `provider=mcp` 的许可必须含 `purpose=csv_read`、字段 `edition`、操作 `probe` 和 `call`。两个操作均计入 `max_calls`，仅余一份额度时连探测也不启动。一个调用周期使用同一时限，最长不超过许可时长及剩余有效期。

探测和调用分开预留。探测记录提交后才能启动进程。只有工具列表全部通过检查，网关才会确认探测，并重新核验权限、预留调用。已完成的探测在撤销时仍保留；调用没有被授权，不会派发。每次预留的去重键覆盖阶段代次、许可、计划摘要和操作。同一代次的同一版次至多执行一次。等待回应期间定期核验授权。服务没有远端收费，已确认操作的外部费用为零，未确认记录保持 unknown 且金额留空，不自动重放。不虚构服务商回执、输入或输出 token。

成功证据含 `available, reason, server, version, tool, edition, protocol, tool_digest, plan_digest, calls` 和已验证的 `sha256, n, sum, mean`。调用标识可逐条追溯至 `_m2_calls` 的操作、状态、许可、参数摘要和结果摘要。协议失败时只返回本地错误分类和必要标识，前置拒绝抛出领域错误。过期或失效的旧授权不能登记新的通过证据。模拟写和实机只读的综合 T18 判定仍由上层验收流程完成。

`tests/test_m2_mcp_pilot.py` 使用独立 PostgreSQL 测试模式和离线 stdio 替身，核对实际请求发出前的已提交记录、两版结果、并发去重、撤销会话、阶段撤回、策略变化、暂停、恢复与未知操作冻结。测试数据库中的阶段记录仅用于构造前置条件，不得导入正式验收。
