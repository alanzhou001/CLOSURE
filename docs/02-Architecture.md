# 02　总体架构和跨子系统协议

**v1.1.1 设计基线。** 目标是一位 owner 在本地管理多个科研、工程及个人项目。最小发布单元为一套模块化单体与若干可独立重启的执行进程。下面的八个子系统是同一应用内的职责边界，统一使用 Kernel 的提交服务与一份权威数据库。

## 1　部署边界

```mermaid
flowchart LR
    UI["同源工作台与本地控制 CLI"] --> API["本地 API 与授权查询"]
    API --> K["Kernel 命令服务"]
    K --> PG[("PostgreSQL")]
    PG --> Q["投影与 SSE"]
    Q --> UI
    K --> F["内容寻址文件库"]
    S["调度进程与监督器"] --> K
    W["受限 Worker"] --> API
    G["可信工具网关"] --> K
    G --> SIM["M1 独立模拟接收器"]
    G -. "M2 另行准入" .-> EXT["已授权工具或模型"]
```

候选实现为 Python 3.12、FastAPI、SQLAlchemy、Alembic、PostgreSQL 16，前端 React、TypeScript、Vite、React Flow，同源 HTTP 和 SSE。M0-01 冻结实测兼容版本。API、scheduler 进程都调用同一 Kernel 实现，不开放通用内部写接口。Worker 无 DB 写权限。网关是可与本地服务同部署的受信任模块，运行时与外部工具进程保持独立。文件库保存在本机，模型调用可能出域，须逐范围授权。默认无中心消息中间件、分布式调度或外部向量数据库。

## 2　八个子系统

| 子系统详设 | 负责回答的问题 | 输出给下一环节 | 决定权的限制 |
|---|---|---|---|
| [01 Goal](subsystems/01-Goal.md) | 用户要求交付什么，哪些节点对应必需标准 | 版本化目标、项目 DAG、验收映射及进度 | 不派发执行，不自行签署通过 |
| [02 Cognition](subsystems/02-Cognition.md) | 下一步应分解、澄清、委派还是停下 | PlanningSnapshot、PlanProposal、后继图建议 | 提案不能直接授权、扣款或启动模型 |
| [03 Decision](subsystems/03-Decision.md) | 现在哪些组合可执行，选哪个、预留多少 | 可行集、排除原因、候选排序、费用上界 | 不写账，不调用运行时 |
| [04 Composition](subsystems/04-Composition.md) | 哪个身份可使用哪一版能力 | 固定 spec、能力修订、探测结果、绑定清单 | 角色声明不能扩大有效授权 |
| [05 Execution](subsystems/05-Execution.md) | 怎样持租约执行、传递消息并向网关提议动作 | 运行结果、文件、用量、动作提案和回执 | Worker 不结算外部效果，不判定最终验收 |
| [06 Knowledge](subsystems/06-Knowledge.md) | 用了哪版依据，谁有权读，什么已经失效 | 输入清单、受限上下文、版本与文件证据 | 检索命中不能替代来源授权 |
| [07 Verification](subsystems/07-Verification.md) | 当前成果是否符合冻结标准 | 指派、判定、证据、失败和改进建议 | 不修改标准，不直接写任务成功 |
| [08 Kernel](subsystems/08-Kernel.md) | 哪个变化可合法提交，失败后能否继续 | 当前状态、预算、事件、回执和恢复结论 | 不内嵌业务推理或供应商 SDK |

推荐包布局为 backend/closure 下的 goals、planning、decision、composition、execution、knowledge、verification、kernel。其外为 adapters、api、web、migrations 和 tests。规则模块只依赖值类型及显式端口。Kernel 组织调用并接收领域变更集，领域模块不得反向直接调用另一个模块的写仓库。只读投影可合并多域资料，仍须在查询时授权。

## 3　一次任务从创建到验收

| 次序 | 在事务之外准备 | Kernel 单次提交的事实 |
|---|---|---|
| 1　定义目标 | owner 建 Space，拟定两条标准和首项目 | mission.create 原子创建目标、标准和首项目。Project.version=1，graph_revision=0 |
| 2　固定输入 | owner 导入原始文件、提议知识。独立检查者核验来源 | 接受该版本并递增知识代次。拒绝提议不移动接受头 |
| 3　形成计划 | Cognition 在可见状态上提出 A→B，Goal 验证边和映射，UI 显示预览 | graph.revise 重验版本、范围、图和标准，分配正式节点 ID，变更图指针。B 等待 A |
| 4　选择执行 | Composition 确认能力，Knowledge 准备输入清单，Decision 解释候选与上界 | 重验可行性，预留额度、记录决策、固定快照和绑定、建立 queued Run。任务仍 ready，但不可二次入队 |
| 5　执行 | Worker 领取与换票后按指定版本读材料、运行、准备文件 | claim 将 Run 和 Task 转 running。上传先落盘后引用。finish 只结束执行并触发验证工作 |
| 6　验证 | Verification 指派人选、读独立证据、重算结果 | 同版 PASS 与 Task 成功、成果引用及事件同一事务。然后才允许派发 B |
| 7　修订 | 新输入被接受或标准修改 | 旧成果退出当前进度，旧 Run 和 PASS 留存。预览和提交后继图，修订后的结果独立验收 |

程序启动、睡眠恢复、轮询时钟、收件和未处理通知都不构成新的模型请求。只有经过准入的具体工作可运行。默认一个任务只选一个符合要求的 Agent。Team 可以调整成员和协调人，不改变 Task 依赖或资源授权。

### 3.1　委派与等待

原图为 P→B。父在运行中提交 task.delegate，锁定父任务、图、标准、授权和预算。在同一事务结束原父 Run 为 yielded、原 P 标为已替代并 cancelled，分配子 C 和后继 P′，生成 C→P′→B 并迁移验收映射。C 通过后以委派 ID 和图修订唯一唤醒 P′。父槽即时释放，单槽也能执行。后继沿用未完成的执行轮，不能借换 ID 增加额度或重试机会。

### 3.2　审批与未知效果

```mermaid
sequenceDiagram
    participant W as Worker
    participant K as Kernel
    participant O as Owner
    participant G as Gateway
    participant X as 接收方
    W->>K: 提案 R1 与动作槽
    K->>K: 分配或找回意图，固定授权对象，R1 yielded
    K-->>O: 展示目标、用途、参数、上限和期限
    O->>K: 指定批准版本与摘要
    K->>K: R2 重新准入，重验并消费，记 dispatching
    K->>G: 仅一次派发权和冻结参数
    G->>X: 发送
    alt 取得可信回执
        X-->>G: 接收证据
        G->>K: 逐次确认与费用，R2 yielded
        K-->>W: R3 业务续段重新领取和验证
    else 断连或超时
        K->>K: R2 unknown，Task blocked
        O->>K: 对每个尝试分别核对
    end
```

R1 只产生提案。获批后由受控的派发 Worker 领取 R2，可信网关通过内部命令申请发送权。业务意图 ID 不随审批、租约、图或预算变化。R2 只做一次派发，不能提交业务 finish。确认后 Task 从 running 经 blocked、pending 回 ready，重新准入 R3 继续业务。若原动作已确认，只引用已有回执。未决动作不自动重发。只有证明确未发生，才可在同一意图下另行批准和建立尝试。动作结果、费用、运行结果和任务验收各自可查，不靠一个总状态推断全部事实。不承诺外部恰好一次。

### 3.3　跨域交接时必须重验的事实

| 交接点 | 上游交付与下游核对 | 拒绝后如何恢复 |
|---|---|---|
| Goal → Cognition → Goal | Project.version、图修订和标准版本一起进入规划。首图可为 0，执行中委派至少为 1。提交检查当前责任集合 | 陈旧提案重读。每个项目单独重映射，责任未清不显示完成 |
| Composition → Knowledge → Decision | BindingOption 提供实际能力，Knowledge 先筛可读输入，Decision 再核预算和可行性。未能构造快照的候选只留排除原因 | 换能力或输入后重新构造、重新估算，禁止向执行器传递无快照候选 |
| Decision → Kernel → Execution | 已选 Candidate 与预算、快照、执行绑定在同一次准入固定。领取从排队转运行，只消费一次槽和恢复点 | 未领取取消只退回可证未用预留。失租重算，不重领原 Run |
| Execution → Knowledge → Verification | 文件或知识版本必须有来源、版本和正文散列。产物先落盘再提交。输入散列和候选散列分开 | 丢文件、换版或撤权后拒绝旧提交。已成功执行可在原材料仍有效时重新指派 |
| Verification → Kernel → Goal | 独立主体逐键核对，只有当前证据 PASS 才推进任务、目标与后继 | 未分配、弃权和失效分开记录。找不到人不烧执行次数 |
| Kernel → 全域 | 每次重要提交在统一锁序内复查授权、执行代次、任务版本与数据库时刻。费用和外部事实可在业务失效后追加 | 恢复时先查持久暂停与旧备份缺口，禁止通过重放事件重发工具 |

对应的[联动校验](../scripts/check_handoffs.py)把跨文件假设变为可复查的样例与拒绝断言。所有串联场景都使用合成记录。

## 4　状态与拒绝条件

以 [states.json](../contracts/states.json) 为转换上界，具体触发还需满足本节和各域守卫。终态拒绝覆盖，回执和独立核对结论允许追加。

- Space、Mission、Project、Team 共用 active、paused、archived。归档先排空，重开需重新授权。Mission 是否完成取决于当前必需条目的有效覆盖，与生命周期正交。
- Agent 从 provisioning 到 ready，与 paused 互转，归档前无活动执行。TTL 和撤销由 supervisor 处理。身份与 spec 版本、私有 Session、单次 Run 分开保存。
- Task 新建 pending。依赖通过后 ready，领取才 running，成功返回转 verifying，只有独立判定可到 succeeded。失败在可安全重做时回 ready，否则 failed 或 blocked。blocked 必须记录原因，经 pending 重新检查。pending→verifying 仅用于已有成功候选、等待独立指派后恢复验证，必须引用原成功 Run、原始清单和有效版本，不能跳过执行。取消关闭业务工作，不抹除核对责任。
- Run 只从 queued 领取一次。running 可以 succeeded、failed、cancelled、unknown 或 yielded 收束。失租旧票不能续用。能证明纯计算且无未知效果或费用时允许新尝试，其他未知情况人工核对。原 Run 保持终态。
- Review 从 pending 进入 pass、fail、abstain 或 superseded。审批从 pending 到 approved、denied 或 expired，approved 可 consumed、revoked 或 expired。发送尝试从 dispatching 到 confirmed、no_effect 或 unknown，unknown 的后续结论来自可信证据。投影随追加事实变化，原始发送记录不改写。

## 5　实现约束与指标

默认心跳 30 秒、租约 90 秒，每项目并发 2、全局 4。验证另有受限槽，等待审批或验证不能占住执行槽。在队与运行共计容量。父系深度上限 2、每父最多 2 个活动子身份、项目累计 10、全局活动身份 12。每个同版工作单元默认最多 2 轮实际执行，每轮默认最多 8 个续段（不含首段），目标谱系最多 3 轮自动规划、连续 3 轮无进展即停，图默认最多 100 节点。所有上限可在 owner 策略范围内调低，扩容需 owner 显式配置。上限冲突取较严者，实际出站额度默认零。

事务、停机、调度、文件、审批与故障处理遵循 [Kernel](subsystems/08-Kernel.md) 和[数据模型](03-Data-Model.md)。M1-10a 验最小闭环，M1-10b 才验全部 UI、协作、竞争、故障和导出。M2-03a 是模型与 CLI 的共同前置。R 可用历史投影检查合法性，比较未选策略的质量要另做受控实验。

## 6　版本迁移

本版采用新的写入和响应结构，同一路径以必需契约版本头区分。原包没有已发布服务或待迁移数据库。M0 在独立库创建基线，保留 v1.0 原件。若接入试验数据，先停机备份，在副本中逐条回填标准、版本、身份来源和未决账目。无法证明的授权与效果进入隔离，不能默认通过。旧客户端拒绝写入，回退时保留新账本和审核历史。旧版本无法表达未知动作时只允许只读查阅。
