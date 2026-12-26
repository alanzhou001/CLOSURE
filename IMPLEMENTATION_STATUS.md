# CLOSURE · M0 / M1 验收记录

本页保留 M0 与 M1 的历史基线。后续开发详见 [M2 实机验收与局限](docs/M2-Results.md)。

本次范围是 [v1.1.1 交接规格](docs/06-Acceptance.md) 中的 M0 与 M1。源码基线为 [a2c5faf](https://github.com/alanzhou001/CLOSURE/commit/a2c5faf78b4825fe89ecf558d123f07bcce8412f)。两次本机全回归均为 **passed**。仅验收本地模拟模式。T16–T23 未执行，真实模型、外部写入与日程均关闭。

[逐条测试结果](docs/results/cases.json) · [环境、命令、账本、事件、重启和界面证据](docs/results/acceptance.json) · [工作台截图](docs/results/workbench.png) · [实现决策及局限](docs/ADR.md)

## 复核方法

两遍均使用 macOS arm64、PostgreSQL 16.16、Python 3.13.13、Node.js 26.0.0、Chrome 和相同依赖锁。每一遍包含 224 项 pytest、7 项前端测试、5 套 Playwright 集成场景。pytest 各记录 3,611 次测试源码断言通过，包含循环中的重复断言。无失败、无必测项跳过。Starlette 对当前 httpx 测试客户端给出一条弃用提示。

| 运行 | 起点 | 实测总耗时 | 结果 |
|---|---|---:|---|
| `48181ce7ed` | 干净工作树，隔离数据库和独立文件库 | 178.466 秒 | passed |
| `182f452445` | 全新本地克隆，空 HOME，清空环境后离线安装锁定依赖，新数据库和文件库 | 183.653 秒 | passed |

每遍均从 `make acceptance` 启动，包含契约验证、构建、静态检查、pytest、Chrome 和 CLI。测试中的服务重启与数据库重启使用专用临时集群。原始证据保留在本机 `evidence/<完整提交>/<测试或联合检查>/<运行号>/`。每组有 `run.json` 和 `assertions.json`，T15 目录还包含回执、重启观察、浏览器读回和截图。公开摘要仅保留可分享数据和原始文件散列。每个用例可覆盖多个测试组，表内数量不能相加作为总数。

### 真实界面复核

两遍都使用五个独立的空库场景。每个场景单独创建数据库 schema、服务、文件库和浏览器会话。检查模拟动作时，测试用受控命令准备提案和注入丢回执故障，审批、撤销和核对均从页面发起。

| 需求 | 页面与服务端交叉检查 | 实测记录 |
|---|---|---|
| F01、F03、F05 | [工作台](web/tests/workspace.spec.ts)检查首页、两张图、共享团队、决策、评审、快照与账本。[同步](web/tests/transport.spec.ts)检查断线和权限 | 读回与 CLI 一致。环预览无写入，拒绝写入未显示成功，失效任务和历史评审可追溯 |
| F02、F06 | [智能体和消息](web/tests/identity.spec.ts)实际选择两个模拟模型，创建和修改角色、授权、暂停、恢复、归档，丢弃消息首次回执 | A 单次覆盖，B 使用默认模型。修订角色后两次执行保留原规格。两类消息各发两次，保存两条带版本的引用，重放不推进游标 |
| F04、F07 | [目标和知识](web/tests/revision.spec.ts)创建首项目和补充项目，核验文件、定向分享与撤销、修订标准 | 浏览器时钟推进后，已到期分享退出目标列表和黑板。服务端有效期另做事务验证。标准换版后进度由 2/2 变为 0/2，两份历史评审保留，费用仍是 2 |
| F08 | [模拟审批](web/tests/approvals.spec.ts)取消、篡改摘要、批准、撤销、丢回执和核对 | 取消无写入。错误审批摘要返回 409，错误回执摘要返回 422。撤销的动作接收 0 次，丢回执的动作接收 1 次。动作未决归零后仍有 1 笔费用待单独核销 |

复核中修复了 Chrome 冷启动首条测试请求丢失、过期分享残留、旧任务继续链接到新标准以及审批状态重复显示。测试驱动对等待浏览器回复和服务退出设置了时限。使用 [两遍结果比对脚本](scripts/compare.py) 检查各组原始证据及跨运行一致性。

用本轮原始证据复查时，在独立干净的 `a2c5faf` 源码副本根目录解开证据包，保留 `evidence/` 层级，运行 `.venv/bin/python scripts/compare.py 48181ce7ed 182f452445`。两遍的输入散列、输出、回执水位、重启账本、导出行数和控制版本已逐项比对通过。自行重跑时请使用新提交和对应的两次运行号。

## 工作项与证据

由 Codex 实现和运行。M0 初始提交为 `05de589`，后端和 CLI 为 `9385339`，工作台与权限矩阵为 `35434db`，启动修正为 `b76c868`。表中均按最终基线复验，前置项按[依赖表](docs/05-Implementation-Plan.md)核对。独立模块并行开发，未按工作项单独计开发工时，事前估算记作未估。记录的实际耗时为机器验收时间，不代表人工操作时间或使用效率。

| 工作项 | 交付及关联验收 | 主要可执行证据 | 状态 |
|---|---|---|---|
| M0-01 | 环境、锁文件、CI、计划错配负控 | [T01](tests/test_m0.py) | passed |
| M0-02 | 114 种定义、32 条命令、24 个 HTTP 操作、7 个状态机、迁移和失败回滚 | [PostgreSQL](tests/test_m0.py) · [前端契约](web/tests/contracts.test.mjs) | passed |
| M1-01 | 事务边界、幂等、事件和版本 | [T02](tests/test_kernel.py) · [并发](tests/test_joint.py) | passed |
| M1-02a | 首项目、生命周期、受限引导 | [原子性](tests/test_joint.py) · [配对](tests/test_api.py) | passed |
| M1-03 | 文件、知识、授权、固定快照 | [T06](tests/test_domain_transactions.py) · [私有材料](tests/test_audit.py) | passed |
| M1-04 | DAG、替代链、共同标准、循环拒绝 | [T07](tests/test_domain_transactions.py) · [跨图反例](tests/test_audit.py) | passed |
| M1-05 | 评分、过滤、分层预留、可信计量 | [T08](tests/test_runtime_transactions.py) · [策略](tests/test_runtime_policy.py) | passed |
| M1-06a | 受限领取、换票、时钟、租约、容量 | [T09](tests/test_runtime_transactions.py) | passed |
| M1-08a | 独立验收、错版证据、目标进度 | [T06、T07](tests/test_domain_transactions.py) · [规则](tests/test_domain_rules.py) | passed |
| M1-09a | 页面原型与类型、错误边界 | [契约](web/tests/contracts.test.mjs) · [交互](web/tests/workspace.spec.ts) | passed |
| M1-10a | 空库科研样本、评审竞争、暂停重启 | [主流程](tests/test_workbench.py) · [两种顺序](tests/test_domain_transactions.py) | passed |
| M1-02b | 身份、配额、两组共享、归档 | [T04](tests/test_runtime_identity.py) | passed |
| M1-06b | 逐次批准、独立接收、丢回执、恢复 | [T10](tests/test_restart.py) · [故障注入](tests/test_runtime_effects.py) | passed |
| M1-07 | 派生权限、两类消息、委派与单槽恢复 | [T05](tests/test_runtime_identity.py) · [T11](tests/test_joint.py) | passed |
| M1-08b | 预算与动作核对、验证回避、无进展停止 | [T08、T13](tests/test_runtime_effects.py) · [T12](tests/test_domain_transactions.py) | passed |
| M1-09b | 六区、双图、键盘、断线重连、撤权 | [T14 工作台](web/tests/workspace.spec.ts) · [同步](web/tests/transport.spec.ts) | passed |
| M1-10b | 权限矩阵、两遍集成、脱敏导出与备份 | [T03](tests/test_permissions.py) · [T15](tests/test_workbench.py) · [导出](tests/test_export.py) | passed |

## 验收观察

- **T01–T03**　268 个契约样例含 186 正例和 82 负例。交换测试归属、删除依赖、未知命令、阶段错配均被拒绝。验证所有命令的权限和版本规则。锁内回滚不遗留成功回执或投递，并发写入不抢先公布序号，重复消费仅生效一次。
- **T04–T07**　检查共享成员、负责人、深度 2、父级名额、项目累计 10 和全局活跃 12。覆盖分享撤销与到期、同版并发、循环、无效替代、多个项目共同负责一个标准。删除旧责任再重建不能重置用尽的执行次数。
- **T08–T10**　验证 10 中并争 7、未知和实耗核销、超限冻结、等待加分、槽位、旧租约和网关权限。双动作甲乙各接收 1 次，暂停重启前后均有 1 笔未决、已结 3、占额 1、未结 1。另库回读一致。核清动作后再核清费用，最终已结 5，未结 0。
- **T11–T13**　直接消息和频道消息重复提交各一份。单槽委派释放父槽，子失败、过期、撤权或输入失效不放行后继。提交后丢响应走登记凭据取回执。核对评审身份、缺项、伪证、弃权、独立重算、并发批准、停止和无进展上限。
- **T14**　Chrome 在六区操作两种图。拒环预览写入 0 条，权限不足和版本冲突分别读到 403、409。1001 项以六页冻结读取，初始游标 998，补齐并发变化后为 1000。重复帧两次只引起一次读取，旧视图和过期流返回 410，权限失效后清空缓存。跳号和重复帧由测试侧注入。
- **T15**　完整样本核对如下。另设单槽协作、模拟动作、修改标准和评审竞争支线。两遍对照输出散列、检查点、事件水位、结算和控制版本一致。每次脱敏导出含 5 条决策、5 条候选和 5 条证据，撤销会话的多批导出不发布半成品。

| 主项目检查点 | 已结 | 预留 | 未结 | 可用 | 进度 |
|---|---:|---:|---:|---:|---|
| v1 图提交 | 0 | 0 | 0 | 10 | 0/2 |
| A 错值被拒 | 1 | 0 | 0 | 9 | 0/2 |
| A 重试丢响应，取回执 | 2 | 0 | 0 | 8 | 0/2 |
| A 通过，B 入队 | 2 | 1 | 0 | 7 | 1/2 |
| UI 暂停，服务和 PG 重启 | 2 | 1 | 0 | 7 | 1/2 |
| CLI 恢复，B 通过 | 3 | 0 | 0 | 7 | 2/2 |
| 接受 v2，撤下旧成果 | 3 | 0 | 0 | 7 | 0/2 |
| 新版 A 通过 | 4 | 0 | 0 | 6 | 1/2 |
| 新版 B 通过 | 5 | 0 | 0 | 5 | 2/2 |

报告均为 4 行输入的汇总，v1 均值 5.0，v2 均值 6.0。两份输出与[基准文本和散列](examples/m1-reproduction/oracle.json)一致。浏览器暂停后 CLI 读到控制版本 2、水位 90，恢复后为 3、91。反向操作分别为 4、187 和 5、188。浏览器另有一条全程正确的两版支线，结算 4 次。主流程备份在新数据库中核对 7 份文件和游标 188。

## 联合检查与故障记录

| 检查 | 实测结果 | 对应测试 |
|---|---|---|
| review_input_race | 先换版则旧 PASS 拒绝，先 PASS 则换版撤下。正确数值配旧散列也拒绝 | [两种提交顺序](tests/test_domain_transactions.py) |
| ttl_unresolved | 临时身份排空归档后保留未决、历史和未知费用 | [TTL](tests/test_runtime_effects.py) |
| old_run_write | 失租、撤权、轮换、快速重开、撤销 Worker 后旧票读写均拒绝 | [跨入口](tests/test_joint.py) |
| 领取前中断 | 暂停跨重启后保留同一 queued 执行和一份预留 | [重启](tests/test_workbench.py) |
| 领取后且动作前中断 | 纯计算证明可重试后重领。取得发送权后即使无接收记录也先冻结核对 | [租约](tests/test_runtime_transactions.py) · [派发权](tests/test_runtime_effects.py) |
| 接收后确认前中断 | 单动作的接收器独立落盘，重启后先转 unknown，核清后仅续做交付，总接收一次 | [单动作](tests/test_workbench.py) |
| 提交后响应丢失 | Worker 只查受限回执，不重复执行或计量 | [HTTP](tests/test_workbench.py) |
| SSE 断线 | 窗口内续接，窗口外重建。重放没有新增动作 | [服务流](tests/test_workbench.py) · [浏览器](web/tests/transport.spec.ts) |

本轮修复包括撤销 Worker 时不合法的原因码、暂停快速重开后旧票复活、私有正文经通用视图泄露、导出与冻结项目不一致、接受版本到期后读到旧进度、移除旧节点后继续引用旧产物，以及 macOS Make 解释器定位。保留的工程限制见 [ADR](docs/ADR.md)。下一个规划节点是 M2-03a，需单独安排真实接入前的隔离和恢复验证。
