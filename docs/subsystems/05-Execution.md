# 05　Execution　执行、通信与动作网关

执行域从一个已经入队的 Run 开始，到提交结果、交还控制权或隔离未知结果为止。Worker 只持受限凭证，不能写数据库、签发授权、选择自己的评审者或判定 Task 成功。下面给出进程协议与故障断言，实际适配器和隔离效果须按阶段测试。

## 1　进程、输入和持久记录

| 组件 | 收到什么 | 交给谁 |
|---|---|---|
| Worker 主循环 | 登记范围、领取摘要、短期运行票 | 用受限 API 取 RunLease 和 ContextBundle，启动匹配的适配器 |
| RuntimeAdapter | 冻结的任务说明、证据引用、实际能力、用量上限和取消信号 | 完成时返回 RunResult。等待审批或委派通过受限 Gateway 交还控制权。会话仅暴露不透明引用 |
| 消息与产物客户端 | 项目内消息、授权引用和文件字节 | 向 Kernel 提交命令或上传，获取游标和不可变引用 |
| 可信 Gateway | 当前有效的派发授权及冻结目标 | 向指定接收方发送，向 Kernel 内部命令提交回执与费用证据 |
| 本地模拟器 | M1 模拟命名空间的调用和故障脚本 | 将接收次数及回执写入独立持久存储，供测试核查 |

业务 Worker 连接的是受限 Gateway 客户端。它只能提交提案，不能取得网关内部的发送权。承担 dispatch 的网关进程具备受控登记身份和内部命令通道，运行票本身不授予该通道。

Kernel 持有 workers、领取记录、runs、messages、会话引用、审批、意图、发送尝试和费用明细。Worker 只需保留本机待核对的操作键、领取 ID 与安全的恢复提示，凭证交给本地受保护存储。不得把令牌、会话正文、SDK 请求头放进提示词、产物、事件或通用命令缓存。

## 2　登记、领取、换票与取消

外部接口均以 `/api/v1` 为前缀，请求头 `X-Closure-Contract` 固定为 `1.1.1`。以下路径省略前缀。领取、心跳、上传、提案、完成和通用命令每次生成一个 UUID 作为 Idempotency-Key，传输重试沿用该值。bootstrap 和 exchange 走独立的凭证签发协议，普通幂等缓存不得返还明文秘密。

1. **登记。** owner 通过 `worker.register` 限定项目、runtime 与期限。凭 worker_id 和单独交付的本机一次性 bootstrap_token 调用 `POST /worker/bootstrap` 获取 workerToken。成功后引导材料失效。响应丢失且无法确认已取得凭证时，由 owner 撤销后重新引导。workerToken 只允许领取、换票和查询自身回执。登记记录的 trust_class 由受控本机引导推导。普通登记为 business，不能仅靠传入网关 runtime_id 成为 gateway。
2. **领取。** `POST /worker/claim` 带非空 runtime_ids，取登记、探测和请求的交集。交集为空即拒绝。Kernel 在锁内重验符合条件的 queued Run，business 只领 work、resume，gateway 只领 dispatch。按入队时刻和稳定 ID 选一个，绑定 Worker，令 Task 与 Run 进入 running，必要时消费恢复点。无任务返回 `lease=null`，下次轮询换新键。非空 lease 只给 claim_id、run_id、fence、lease_until。响应丢失时原键不能再领第二个 Run。
3. **换票。** `POST /worker/exchange` 按 claim_id 校验当前领取归属、实例与执行代次、登记与租约，发短时 runToken。响应丢失可凭同一有效领取重新签发，旧票失效。换票不延长租约。每个 Worker 对同一领取串行换票，迟到响应不得覆盖新票。心跳和业务写入共用可更新的票据引用，换票期间暂停新请求。凭运行票取 `GET /worker/lease` 后按 segment_kind 分流。禁止查看其他项目或全局事件。
4. **续租。** 默认每 30 秒向 `POST /worker/heartbeat` 发送 run_id 和 fence，租约默认 90 秒。新心跳新键，重传不延长两次。续租后换新票，票期不能越过租约、登记期限和当前段的硬截止时刻。所有运行期读写都核当前授权、任务、Worker 和票据。上下文失效时中止，不能把旧输出直接提交给新图。
5. **收束。** 停止信号、撤销、失租或无法确认仍有执行权时，先阻止后续调用，再发协作取消。对宿主子进程给有限退出时间，超时按受控进程组处理。拦截迟到输出，保留已发送动作供核对。owner 用 `worker.revoke` 撤销登记后，旧凭证不能再读取结果。重启时不能按 PID 猜测 Run 仍有效。

### 2.1　运行票的两种权限边界

业务段领取后，RunLease 含当前 task_version、project_version、绑定和准入时固定的输入。只有具备全图读权的改图者可取完整 GraphView。团队调整和知识提议经 `GET /worker/targets/{target_kind}/{id}` 读取授权目标的 WriteBaseline。team 返回团队版本，knowledge_item 还返回 accepted_revision。版本冲突需重新读取、核对后再决定是否重提，不能用当前值覆盖旧输入。

| 项目 | work 或 resume | dispatch |
|---|---|---|
| 执行对象 | 调用获准的业务适配器。work 无恢复点，resume 必须关联已消费的恢复点 | 只有可信网关运行时，可处理一个 dispatch_intent_id 和其恢复点 |
| 输入 | 按 snapshot_id 请求 `GET /worker/context/{id}`，核 RunLease.binding.input_manifest_hash。续段凭 checkpoint_refs 取授权材料，按 actions 引用已确认回执 | 不给业务上下文、图、技能、检查点、私有会话、AgentSpec 或模型。objective 和 criteria 仅含通用说明“执行已批准动作”“记录可信回执”。actions 只有所派一项，运行票 allowed_actions 为空 |
| 可写路径 | 有权命令、上传、提案、心跳与 finish | 运行票只用于取本段 lease 和心跳，外部业务读写及 finish 全部拒绝。申请派发权、冻结参数和回执通过受信内部命令 |

```text
process(claim):
    ticket = exchange_current_claim(claim)
    try:
        start_heartbeat_and_cancel_watch(ticket)
        lease = get_current_lease(ticket)
        if lease.segment_kind == "dispatch":
            require trusted_gateway_process()
            return execute_one_frozen_intent(lease)
        gateway = scoped_client(ticket, lease.binding)
        result = adapter.execute(lease, gateway, cancellation)
        verify_registered_refs(result.output_refs)
        return finish_once(lease.run_id, lease.fence, result)
    on kernel_terminal_receipt(receipt):
        return receipt
    finally:
        stop_heartbeat_and_discard_run_credentials()
```

业务适配器经受限客户端按需读上下文。Kernel 在 Run 锁下串行处理 finish、委派、改图移交和待批提案，只有第一个成功收束，迟到请求不能再产生事件或占额。对于已经提交的终结命令，包括委派、待批提案和合法的规划节点自我替代，收到 Kernel 回执后立即收束，不再发 finish。正常返回用 `POST /worker/finish` 提交 run_id、fence 和 result。成功至少一份有效输出且失败码为空，失败必须给错误码。cancelled 或 unknown 只报告本次执行的观察结论，不能据此断定某个在途动作未发生。finish.result.usage 只与可信计量记录核对，不能作为第二次扣款或自动释放未知额度的依据。yielded 不能由 Worker 自报。

**响应丢失。** 在每个请求边界处理超时，不能笼统地结束当前 Run。领取、上传等操作仍有权时按原键原体取原响应。已终结或失租时用有效登记凭证调用 `GET /worker/receipts/{id}`，以原操作键 UUID 查本 Worker 脱敏提交状态。committed 不再重复业务操作，rolled_back 先核失败条件和当前执行资格。查不到记录不证明外部操作未发生。失去领取资格后停止业务，交给监督器。交换票据只可凭同一仍有效的领取重签，不能通过回执还原令牌。

## 3　消息、委派和文件

- `message.send` 由 owner 或有权的运行主体提交。收件人和项目频道二选一，Kernel 推导发件人，核验回复目标和每个引用。用消息 ID 去重。订阅通知只提示有变动，`GET /worker/messages` 按提交顺序的游标取回，逐页重验收件关系、项目与当前读权。Inbox.items 以 id、version 和 data 返回。客户端处理成功后才推进 next_cursor，崩溃可重读同页。仅保留游标和已处理 ID，撤权清除旧缓存。收回权限后旧游标不可用。消息本身不启动模型，不改变图依赖，也不默认并入后续上下文。
- 真正委派用 `task.delegate`。若同项目仍有其他未收束执行、评审或独立恢复点，先拒绝可能破坏旧图的委派，父不得占槽等待。同一事务保存恢复点、子任务、父后继与额度分配，原父 Run 为 yielded，原票立即失效。父不阻塞等待。只有独立验收通过的子任务才可唤醒后继。重复委派响应丢失应查回执。见[规划与委派](02-Cognition.md)。
- `POST /worker/artifact` 上传小文件。M1 严格解码后限 1 MiB，校核散列、类型与作用域，再把引用加入输出清单。越权引用整笔拒绝。证据通过 `GET /worker/evidence/{id}` 携带 kind、version 查询参数按授权清单读取，验证票只读指定证据。上传成功但 finish 失败不产生通过记录。

**恢复材料来源。** Effect 和 TaskDelegate 均不接受自报 checkpoint。交还时由 Kernel 固定原输入清单及获得授权的中间产物引用，另存已完成的动作槽、证据与下一步目的。适配器需要保留的中间文件须先按登记的恢复规则上传，缺少必需材料则拒绝交还，不把私有会话当作必需材料。resume 准入时从原清单、获准恢复材料及已验收的子任务产物构造新快照，逐项复查可读性和散列。checkpoint_refs 是本段清单中的获准子集，必要项失效或超限即阻塞。可信回执由 ContextBundle.actions 与 RunLease.actions 按意图独立绑定并复核，不混入 refs、input_evidence 或 checkpoint_refs。dispatch 只核原冻结清单摘要，不下发这些材料。

## 4　从提案到发送回执

### 4.1　业务段提出动作

**准备。** Worker 通过 `POST /worker/effect` 提议工具、目标、参数和动作槽。禁止 Worker 声明已执行、指定可信摘要或提交最终结论。Kernel 从任务谱系找回 intent_id，锁定工具修订、模式、账户、真实目标、参数、引用内容版本、输入、预算上限、用途、权限范围、风险、策略版本与期限。解析时拒绝重复键和含糊输入，补齐默认值后按 JCS 规范化，对 UTF-8 字节算 SHA-256，记为 64 个小写十六进制字符。展示决定性参数和费用上限，不能只展示摘要。

外层 Effect 包含 run_id、fence、slot 和 action。M1 仅允许 simulated，目标命名空间为 local-simulator，副本数固定为 1，引用的产物版本须在授权清单内。业务动作槽与模拟接收位置分别保存。M2 的 live 目标绑定账户和目的地。params_schema_id 必须匹配已授权工具的冻结修订，按服务端登记的参数定义再次校验。拒绝外来文档自行指定的授权范围、未声明字段及额外去向。

**防止重复。** 锁定谱系后按业务动作槽、业务指纹与已授权发生序号核对历史尝试及恢复台账。相同动作换 Run、换槽名或换图均沿用原意图，不能因此取得新的发送资格。相同槽不同含义先拒绝，无法证明为独立新动作则交 owner 澄清。已确认动作只取原回执。未决动作继续核对。已存在的待批申请按原记录展示，不另开恢复点。发送结果和费用未知分别追踪。

**审批版本。** ApprovalObject.account_refs 按预算单位稳定排序，每单位只列一个归属叶账户，kind 为 budget，version 在这里取账户的 config_revision。余额的预留与释放只变实体版本。tool_binding_hash 覆盖排序后的全部归属和约束账户及其配置修订、工具与参数定义、目的地、定价和出域策略修订、授权代次。授权对象还绑定 input_manifest 与精确费用上限。审批后不能改用同名不同修订的工具，也不能单凭余额行版本变化使正常续段失效。

**等待。** 确认至少余两段和足够时长后，在同一事务创建 pending 审批、派发恢复点和业务恢复材料，提案 Run 以 yielded 收束，Task 因 WAIT_APPROVAL 阻塞。按既有调用明细结算，释放槽和可证未用的预留。owner 才能用 `approval.resolve` 决议。拒绝或到期保持阻塞。未消费的批准可由 `approval.revoke` 撤销。等候时间跨过原租约不影响已保存的请求。批准只解除审批这一项阻塞，经 pending 重新检查才可进入 ready。停止、预算不足或其他条件未满足时不能入队。

### 4.2　派发段与业务续段

**未消费即失效。** 若批准被拒绝、到期或撤销，先使旧派发恢复点失效。已入队的派发段取消并退回证实未用的预留，已领取但未获发送权的段立即停用并排空。没有对应尝试时不能用 run.reconcile 重开，普通 retry 也不能恢复该资格。owner 预览后以 graph.revise 显式替换被阻塞的任务，后继的 supersedes_id 须指向该任务，并在 reason 说明重提范围。只认 owner 显式提交的替代关系，不能按理由文本推断授权。该决定只允许后继重新提案。仍须核原意图、未消费事实、当前版本和剩余次数，再建新申请。换后继不得解除未知或已发生动作的禁发限制。

**申请。** 网关 Worker 领取 dispatch 段，可信 Gateway 以内部身份和该段的有效领取申请发送权。Kernel 按全局顺序加锁，复核未暂停、租约、原授权、输入、策略、目标、实际预留、摘要和收尾所需续段与时长。当前意图已确认或有未决尝试时拒绝。服务端读取原冻结对象，不能改用 Worker 提供的参数。一个事务消费 approved、登记 dispatching 尝试、建立本次 charge_id 对应的计量明细。只有首次取得本次发送权的调用者可发送。重复请求只返回状态，不能重发权限。

**发送。** 网关在数据库事务外发送一次，出站前再查停止与有效期。禁止适配器或 SDK 私自重试。提供商有幂等键时沿用意图记录的 provider_key 并核作用域和有效期。派发权提交后失联按未知处置，不能仅凭“未收到发送指令”重开尝试。若有可信证据确认请求根本未发，登记 no_effect。事件重放与恢复扫描都无权重发。

**收束。** 仅可信网关以 EffectSettlement 回报。检查 intent_id、attempt_id、绑定、接收方记录及证据一致性。重复回执不再扣款或生成新的恢复点。若原派发 Run 仍有效，Kernel 在同一事务内结算费用事实、释放执行槽并执行下表。迟到回执与失租、取消竞争时，先提交的 Run 终态不变，独立证据与账务仍需追加。

| 当次结论 | 派发 Run 与 Task | 后续 |
|---|---|---|
| confirmed | Run 为 yielded，Task 从 running 转 blocked，保存业务恢复点 | 原动作只读引用，Task 经 pending 重验后才可 ready，由新的 resume 段继续 |
| no_effect | Run 为 failed，Task blocked，建立核对单 | 有证据确认未发生，允许 owner 对原意图申请新批准 |
| unknown 或派发后无法取得可信回执 | Run 为 unknown，Task blocked，未知支出保留 | 按尝试核实。确证已发生时只创建业务恢复点。确证未发生时按下一节重批 |

恢复时仅在任务仍可续做、图和授权有效时唤醒。已取消或被替代的任务只能追加核对事实。原提案 Run 保持 yielded，原失联 Run 保持 unknown，最终交付仍须经业务段 finish 和独立验收。派发回执本身不能将 Task 置为 succeeded。

### 4.3　对账与串行多动作

owner 按 `run.reconcile` 的 case_id、run_id 和各项版本，逐条提交 effect_confirmed、no_effect_confirmed 或 unresolved。分别对应尝试投影 confirmed、no_effect、未知保持。核对单和发送尝试必须属于同一派发 Run。未列项不变，重复 attempt_id、跨域、矛盾或无证据确证均拒绝。已知后迟到的相反证据须隔离调查，不能静默覆盖。费用走独立的 `budget.reconcile`。

**核清后重批。** request_reapproval 只列本次 items 中已证实未发生的 attempt_id。若先只核清，可在原单最新版本重申同一结论及证据，不能重复结算。锁内验证任务仍可续做、原意图无其他未决或已确认发送、旧尝试未产生过新批准且剩余次数与时长足够，再按原冻结业务参数原子生成新 pending 审批和派发恢复点。重新计算策略、费用上限和期限。原批准仍 consumed。更改目标、内容或业务含义需重新预览及单独授权，不能借旧核对单换参。

**T10 示例。** 一次提案只产生一个待发动作。两个动作串行跨 Run 验证，不能向一个已 yielded 的 Run 再交第二份提案。

| 顺序 | 发生的事实 | 当前可执行的下一步 |
|---|---|---|
| R1 work | 提议甲，R1 yielded | 批准后启动 R2 |
| R2 dispatch | 甲确认，R2 yielded | R3 只能引用甲的回执 |
| R3 resume | 继续执行并提议乙，R3 yielded | 批准后启动 R4 |
| R4 dispatch | 乙已收但丢回执，R4 unknown | 重启、改图或重复通知均不重发。先核实乙 |
| R5 resume | 已核实乙发生，引用甲乙凭证继续生成交付物 | 甲乙各接收一次，审查交付物 |

另测 R4 的乙被证实未发生。原批准不可重用，经新批准和预留，R5 改为 dispatch，只派发乙。确认后 R6 resume。正常核清支线用 4 个续段，重批支线用 5 个，均只有一个执行轮。各段实际用量逐次留存，不能因为共享轮次合并或省掉费用。

## 5　适配器落地与签收

每种适配器实现 probe、execute 和 cancel。按运行时、配置修订、宿主及账号读探测结果，能力过期先停止新调用。API 模型仅发送获准的上下文片段，保存调用 ID 和可观测用量。CLI 单独限制进程、文件根目录和网络，可写范围只含隔离工作树。MCP 工具清单先与 owner 允许集求交，再按冻结的输入定义校验参数。运行时私有检查点只能恢复获准的本地步骤，严禁重放已发或未知动作。

| 工作项 | 专门限制与测试证据 |
|---|---|
| M1-06a、M1-07 | FakeRuntime 按脚本产生延迟、故障和用量，DeterministicRuntime 对固定输入计算。T09 验换票和失租，T11 验消息撤权、单槽委派，M1-10b 补 T03 全入口越权拒绝 |
| M1-06b、M1-08b | T10 真实断开并重启测试 PostgreSQL，检查独立接收计数。T13 覆盖审批等待超过 90 秒、并发消费、撤权及变参。M1-10b 的 T15 必须零真实调用 |
| M2-03a、M2-01 | 先以无网络替身核对出域字段、取消和账本。T16 以两家提供商的异构模型实测，失败降级重新授权、探测和预留。不能把订阅额度冒充实付金额 |
| M2-02 | T17 分开记录 Codex、Claude Code 的版本、隔离工作树、路径限制与取消结果。禁用未经批准的外写。无法约束内部工具时保持 unavailable。会话恢复需输入、授权和策略仍匹配 |
| M2-03b、M2-04 | T18 通过 broker 探测 MCP，仅放行明确授权的工具。恶意描述视为数据。分别记录模拟写、实际只读和另获批准的实际写。T19 用独立接收方验证还原旧库不重复发送 |
