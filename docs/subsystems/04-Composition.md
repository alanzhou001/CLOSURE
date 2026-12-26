# 04　Composition　能力登记、配置与探测

## 1　给一次执行确定可用组合

Agent 是可以长期复用或到期归档的身份。AgentSpec 描述某一版角色、任务偏好、模型和工具。某次 Run 采用哪一版规格、哪个运行时及模型、可读哪些范围，要结合当前配置、探测事实和授权判定。即使两个 Agent 使用同一份模板，也要分别核对实际授权。

本域维护登记规则和匹配逻辑，向 Decision 提供可供筛选的组合及排除理由。Kernel 管理 Agent 状态、凭证、授权、额度与最终提交。Execution 执行探测和工具调用。Composition 不接触任务正文中的秘密，不自行申请权限，不直接发起业务调用。

| 组件 | 输入 | 结果 |
|---|---|---|
| 能力目录 | 受控配置引用、种类、模式、是否启用 | 稳定 UUID、不可变配置修订、当前状态 |
| 规格检查器 | AgentSpec、能力目录、项目与祖先约束 | 已解析的引用集合、冲突字段、有效限制 |
| 探测协调器 | 指定运行时修订、宿主环境、允许的探测方法 | 有时效的 Capabilities 或可解释的不可用原因 |
| 组合解析器 | 固定 spec、任务要求、探测、授权、单次覆盖 | 内部 BindingOption 列表，含可选运行时和模型、实际修订、必需工具、有效范围及排除依据 |

## 2　能力和规格如何落库

owner 经 `POST /api/v1/commands` 提交 `capability.configure`。首次 `capability_id` 和 `expected_version` 均为 null，更新传现有 ID 与 Capability.version。配置含 `alias, kind, mode, config_ref, enabled`。别名只用于查找和展示，在同一模式、同一种类内唯一。对外所有能力引用使用 UUID。禁止把已有模拟能力改成真实能力，变更种类或模式需新建身份和单独授权。

| kind | 可登记的内容 | 执行约束 |
|---|---|---|
| runtime | 执行适配器、可用宿主及运行限制 | 需要 `runtime.execute` 和匹配的 Worker |
| model | 提供商、模型标识、计量与定价修订 | 需要 `model.invoke`，另验账户、用途与出域许可 |
| tool | 参数规范、允许目标、风险、执行网关 | 需要 `tool.invoke`，高风险操作另经逐项审批 |
| skill | 版本化说明和所需工具清单 | 缺工具或权限时不可用，说明文字不能产生授权 |
| policy | 可执行的规则版本和上限 | 对既有约束取严，模型输出不能发布新策略 |
| permission | 绑定一组允许授予的命令或读取动作 | 与 `grant.configure.actions` 的封闭词表和作用域核对 |

`config_ref` 仅为受控目录键。拒绝未登记的键、路径、任意导入名和凭证值。版本记录包含非秘密配置摘要、适配器版本与定价依据，实际凭据只由受信任组件在允许调用时取得。M1 只启用内建 simulated 配置，拒绝 live 分支，返回 501 `FEATURE_DISABLED`，不为检查配置而访问真实端点。

**权限与版本。** 权限取交时逐个检查“主体、范围、能力 ID、动作”四项。拥有 A 工具的 tool.invoke 和读取 B 的许可，不能组合成调用 B。AgentSpec 只声明运行时、模型、技能、工具、上下文范围、policy_id 与 limits。命令边界由该策略修订限定，并受当前 Grant.actions 和运行票的更窄范围约束。不能凭角色描述补齐策略未允许的命令。读取与写入分别核验。owner 通过授权命令为 Agent 设置权限，principal_id 取目标身份的 UUID，Scope.id 取对应资源 UUID，全局范围用 system.global_scope_id。核验实体种类与范围，禁止把 Worker、运行票或 Team 充当可授予命令的 Agent。需要改图的主体还必须有完整图读权。所有连接器在最早可用阶段和实际出域范围内运行。

数据库将逻辑能力及当前指针与历史修订分开。能力 ID 加修订号唯一，更新以同一事务追加修订、移动指针、递增资源版本、使不匹配的探测失效并通知重新筛选。探测事实另存，不能靠一次刷新改写历史配置。旧 Run 保存实际采用的版本清单。配置回退通过追加一个引用已核实配置的新修订完成，不能抹掉中间版本。

## 3　身份、模板和可用状态

1. `agent.create` 提交 `project_id, spec, allocations`。owner 创建根身份，运行主体的父身份只从有效运行票推导，不接收 `parent_id`。Kernel 检查运行中父身份、`can_spawn`、显式 `agent.create` 授权和所有祖先上限。子声明不得增加工具、可见范围或资源。分配按单位去重，空分配不产生额度。创建身份、第一版 spec、授权上界、份额与计数同一提交。父级运行票必须来自 work 或 resume。dispatch 段不能派生身份。
2. 默认根深度 0、最深 2、每父最多 2 个活跃子、每项目累计 10 个身份含根、全局同时活跃 12。provisioning、ready、paused 和未排空身份均计活跃，归档只释放活跃数。子树的未使用份额受保护，详见[资源分配](03-Decision.md)。成员加入另一 Team 不重复创建或转移能力。
3. spec 中的运行时、模型、备用模型、技能、工具及策略按种类校验。确定性执行允许 `model_id=null`。备用列表去重且不重复主模型。上下文声明只是可用范围的上界。M1 通过 `templates` 读取预置的不可执行规格，也可在 Studio 从历史规格复制。只复制可见的规格字段，不沿用身份、会话、凭证和额度。重新校验引用后进入普通创建流程。
4. supervisor 在完成登记和必要探测后才把 provisioning 变为 ready。owner 用 `agent.revise` 携带 Agent.version 追加不可变规格，不能借修订改变身份种类、父系或延期。新 Run 重新解析。改角色文字不重写旧 Run。撤权、停用及策略收紧对旧 Run 仍即时生效，必要时取消和隔离。
5. persistent 的 `ttl_seconds` 为空，ephemeral 为正整数。创建时按数据库时钟写到期时间，暂停或重启不延长。到期先禁止领取和后续动作，监督器排空后归档，待核对动作留给 owner。暂停后禁止新派发，旧 Run 实际收束才释放执行槽，恢复时重查到期、授权和探测。busy 从当前执行租约推导。

**子身份来源。** 运行主体派生的身份仅属于本次受权项目。Kernel 从父当前有效且允许向下委派的授权中，按子声明和上级策略收窄，形成受父系约束的派生授权。每项保留来源与范围，祖先暂停、到期、撤权、归档或策略收紧后立即重验。后续扩大父权限不会扩大既有孩子的上界。不能从父票复制凭据，也不能仅凭子 spec 自行取得权限。缺少可执行权限时留存明确不可用原因。

**份额与模式。** 业务运行从冻结的能力配置推导模拟或真实模式。同一组合中的模型和动作工具不得靠别名转换模式。owner 建根时 allocations 为空，额度从预算配置建立。子身份的 allocations 从父授权的同模式、同单位余额分配。每个单位只能有一项，不能超过任何祖先的可分配额。task.delegate 指定的子任务额度是同一份额内的使用上限，不再从祖先重复扣减。未配置子份额时不能凭空获得账户余额。显式委派需另核真实分配来源、用途、有效期与父子上限，见[额度规则](03-Decision.md)。

## 4　探测结果怎样进入决策

`RuntimeAdapter.probe(config_ref) → Capabilities` 在提交配置后由受限适配器执行，不在数据库锁内等待。取样前冻结运行时 ID、修订、宿主与账号环境标识。缺少安全探测方法时返回不可用。需要联网、发送数据或计费的探测必须先经过与真实接入相同的准入检查。

- 返回 `runtime_id, model_ids, structured_output, tool_calls, can_cancel, can_resume, usage_units, available, reason, probed_at, revision`。不同模型支持不同能力时分组合保存，禁止把任一模型的支持推广到所有模型。失败原因脱敏，时间为 UTC。未探测在资源中为 `probe=null`，不能按可用处理。
- 按运行时、配置修订、宿主、账号环境和探测代次关联结果。旧修订或旧代次迟到只作历史。超过策略有效期、环境变化、凭证轮换、显式停用都使结果不能用于新准入。对同一组合合并刷新请求，失败有界退避，重启扫描缺失与过期项。禁用能力不会因成功回调重新开启。

```text
resolve(task, spec, registry, probes, grants):
    require current_spec_and_active_identity(spec)
    runtime = registry.require_enabled(spec.runtime_id)
    results = []
    for model in authorized_order_including_model_free_case(task, spec):
        facts = probes.lookup(runtime, model)
        reasons = check_availability_and_freshness(runtime, facts)
        reasons += check_current_scope_and_allowed_actions(task, spec, grants)
        if not reasons:
            reasons += check_required_outputs_tools_and_limits(task, facts)
        results.append(binding_option(spec, runtime, model, facts, reasons))
    return results
```

BindingOption 为内部值类型，只表达配置与能力匹配，包含任务声明的 required_tool_ids 及其工具参数定义。缺任一必需工具即排除该组合。它还没有 Decision 需要的快照 ID、费用估计和排序分数。调度服务在同一读视图补齐这些数据后构造 Candidate。缺少匹配运行时的任务保留明确排除原因，不生成假的 runtime_id。无模型的确定性执行也必须校验登记、授权和限额。

解析器逐个保留失败理由，只有满足硬约束的组合可交给 Decision 排序。入队、领取和工具派发还要按当前事实重查。一次性 `TaskSpec.model_override_id` 只针对下一次获准的业务 Run，在入队事务内绑定并记录来源，预览、失败回滚和幂等重放不重复消费。不得覆盖共享 spec。指定模型无法合法启用时显示原因，不能擅自换到另一家提供商。

### 4.1　领取时使用的绑定

准入事务把胜出组合写入 run_bindings 并关联 Run。Worker 通过 RunLease.binding 读取实际绑定，不能再按别名从全局目录挑选。入队、领取、使用之间一旦发生授权变化，Kernel 按当前事实拒绝或缩小范围。遇到不兼容的修订时停止并重选，不能把新配置偷偷替换进旧绑定。

- **work。** 固定 Agent、spec 及修订，运行时、模型与工具修订，技能、策略、输入清单摘要和本段费用上界。动态参数定义需同时匹配工具 ID 和冻结修订。目标的每个必需工具都须出现在绑定中。
- **resume。** 从已通过恢复守卫的记录读取获准的 checkpoint_refs 与剩余工作。校验输入、主体、能力兼容性及剩余额度。已过期的私有会话不能代替恢复记录。如果切换授权执行人，必须重建可读上下文，不继承上个身份的私有会话。
- **dispatch。** 直接按同一意图的冻结审批对象解析专用网关运行时。普通业务 Agent、spec、模型及私有会话均为空。核原提案主体、出域权限、工具修订、账户、策略、输入和期限，不能因派发者受信而忽略原授权。仅有交接范围内的本地受控登记能赋予 Worker 网关资格。业务 Worker 即使声明同名运行时也不能领取。

## 5　降级、恢复与验收

例如主模型 A 原已通过结构化输出探测，配置更新后旧探测迟到。只有新修订的结果可以决定可用性。若 A 缺必需能力，按许可顺序检查备用 B。即使 B 能生成同样格式，未获该提供商出域授权时仍不得发送。已启动 A 的业务 Run 时先收束并保留其用量和未知项，不能把同一次预留直接移给 B。若需要重做则另开执行轮。仅在准入前排除 A 时，不计一次执行。重新授权、估算、预留并记录新的选择，才可启动受限尝试。已发送且结果未知的外部动作不随模型切换重发。

**重启与诊断。** 从 `GET /api/v1/resources/capabilities` 读启用标记和探测记录，再核对 Agent 的 `current_spec_id` 与 `agent_specs` 历史。配置冲突用 409 `STALE_VERSION`，重新读取版本后再决定是否修订。运行时暂时缺失可标记不可用，等待有限次数的重新探测。注册修订、授权主体、输入和策略均未变化且 `can_resume=true` 时才允许适配器尝试恢复原会话。证据不足时另建会话或阻塞，不能沿用旧权限。

| 工作项与测试 | 观察结果 |
|---|---|
| M1-01、M1-02a、M1-10a · T04、T15 基础场景 | 无真实凭证完成确定性探测和单身份创建。改 spec 后旧 Run 仍指原修订，模拟流程零真实调用 |
| M1-02b、M1-07、M1-08b · T04、T05、T08 | 父已有一个子时并发再建两个，最多成功一个。TTL 到期后禁领，归档不清累计数或未知账项 |
| M1-09b、M1-10b · T03、T14、T15 | Studio 展示当前与历史规格、探测失败、单次覆盖和失效原因。撤权后旧票不能继续使用工具 |
| M2-03a、M2-01 · T16 | 先用无网络替身核拒绝路径，再分别保存两家提供商异构模型的探测、降级授权和费用记录 |
| M2-02、M2-03b · T17、T18 | 两个 CLI 分别验证版本、取消、隔离与会话恢复。MCP 发现的工具经逐项允许才可用，真实只读与写入证据分别记录 |
