# 04　HTTP、领域命令与内部接口

**接口版本 1.6.0。** 统一基址 `/api/v1`，全部客户端显式发送 `X-Closure-Contract: 1.6.0`，不接受旧客户端猜测新字段。使用 [OpenAPI 3.1](../contracts/openapi.json) 及相邻的 [领域 Schema](../contracts/domain.schema.json)。后者含外部和内部类型，按定义名引用，文档根不直接作为请求校验器。命令守卫见 [commands.json](../contracts/commands.json)，状态边见 [states.json](../contracts/states.json)。

## 1　认证和命令归属

O 为本地 owner 会话，W 为登记 Worker，R 为当前运行票，E 为限域证据只读票，V 为已指派的内部验证主体。斜线表示可选的调用者。O 写入必须同时有有效会话 Cookie、允许的 Origin 和绑定会话的 X-CSRF-Token。首次配对使用允许来源与一次性配对材料，随后通过同源 GET /session/csrf 取得令牌。本地 CLI 通过独立配对取得自己的会话，使用已登记的本地控制端来源和相同防伪检查。敏感响应 no-store。防护依据见 [OWASP 的 CSRF 指南](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)。

W、R、E 用不同受众的 Bearer 凭证，不能混用。E 由可信验证调度过程按指派签发，仅授权本轮证据。V 通过内核内部命令提交，外部不得声称 V。运行票可调用的命令还须在 Grant.actions、父系委派、当前项目、owner 策略、spec 声明与运行票范围的交集中。R 的身份来自当前有效领取记录，不能自报 actor、parent_id、reviewer_id 或权限。可见引用在出示和实际使用时分别检查。Agent 授权的 principal_id 即 Agent UUID，Scope.id 采用所指实体 UUID，global 取 system.global_scope_id。

同一浏览器可同时配对旧工作台和 M4。M4 使用 `closure_m4_session`，基础工作台及 M3 使用 `closure_session`。两个名称只代表同一类所有者主体。共享接口按当前实例选择对应的会话，缺失时拒绝，不从另一名称回退。[浏览器 Cookie 不按端口隔离](https://www.rfc-editor.org/rfc/rfc6265.html#section-8.5)。同一主机的两个服务可能都收到两种 Cookie，必须是相互信任的本机实例。Worker 凭据不得与任一种所有者 Cookie 并用。

## 2　完整命令表

`Command = { type, expected_version, payload }`。总共 57 条。M4 命令仅在独立对话工作台开放，带星号的 M4 命令还要经过本地出域策略。星号表示 M1 只允许模拟账户、能力或动作，真实分支最早 M2。无星号的 M1 分支同样受系统阶段和资源模式限制，不能通过配置、授权、嵌套引用或模型覆盖间接调用 live。M3 之前不得创建或读写计划与触发实例。表内 T 编号列示相关回归场景，首次签收以 [05](05-Implementation-Plan.md) 为准。

| 命令 | 载荷定义 | 主体 | 最早阶段 | 主资源 | 版本和附加检查 | 相关测试 |
|---|---|---|---|---|---|---|
| space.create | SpaceCreate | O | M1 | 新 Space | null | T04,T15 |
| mission.create | MissionCreate | O | M1 | 新 Mission 和首 Project | null，锁 active Space | T04,T15 |
| project.create | ProjectCreate | O | M1 | 新 Project | null，锁 active Mission | T04 |
| entity.state | EntityState | O | M1 | 指定资源 | resource.version，分 kind 转换 | T04,T09 |
| team.create | TeamCreate | O/R | M1 | 新 Team | null，锁 Project | T04,T11 |
| team.member | TeamMember | O/R | M1 | Team | team.version | T04,T11 |
| agent.create | AgentCreate | O/R | M1 | 新 Agent | null，按运行身份锁祖先与额度 | T05,T15 |
| agent.revise | AgentRevise | O | M1 | Agent | agent.version | T04,T12 |
| graph.revise | GraphRevise | O/R | M1 | Project | project.version + graph_revision + criteria_version | T07,T15 |
| task.control | TaskControl | O | M1 | Task | task.version | T07,T10,T13 |
| message.send | MessageSend | O/R | M1 | 新 Message | null，重查引用权限 | T03,T11 |
| knowledge.propose | KnowledgePropose | O/R | M1 | KnowledgeItem | 新建 null/0，已有 item.version + accepted_revision | T06 |
| knowledge.review | KnowledgeReview | O/V | M1 | KnowledgeItem | item.version + 待审版本基线 | T06 |
| review.submit | ReviewSubmit | O/V | M1 | Review | review.version + 固定目标和快照 | T12,T15 |
| approval.resolve | ApprovalResolve | O | M1 * | Approval | approval.version + 服务端摘要 | T10,T13,T18 |
| system.pause | SystemPause | O | M1 | SystemControl | control.version，紧急停允许 null | T10,T13 |
| run.reconcile | RunReconcile | O | M1 * | Run 的对账单 | reconciliation.version + 每项版本 | T10,T18,T19 |
| capability.configure | CapabilityConfigure | O | M1 * | Capability | 新建 null，更新 version | T02,T03,T16 |
| budget.configure | BudgetConfigure | O | M1 * | BudgetAccount | 新建 null，更新 version | T05,T08 |
| grant.configure | GrantConfigure | O | M1 | Grant | 新建 null，改撤 grant.version | T03,T11 |
| schedule.create | ScheduleCreate | O | M3 | 新 Schedule | null，冻结 template_task_id 对应版本 | T20 |
| mission.revise | MissionRevise | O | M1 | Mission | mission.version | T04,T07,T12,T15 |
| project.revise | ProjectRevise | O | M1 | Project | project.version | T04,T07 |
| scope.steward | ScopeSteward | O | M1 | Space/Team | 目标 version | T04,T14 |
| worker.register | WorkerRegister | O | M1 | 新 Worker | null，单次本地引导 | T03,T09 |
| worker.revoke | WorkerRevoke | O | M1 | Worker | worker.version | T03,T09 |
| task.delegate | TaskDelegate | R | M1 | 父 Task | task.version + graph_revision + criteria_version | T05,T11,T15 |
| knowledge.share | KnowledgeShare | O | M1 | KnowledgeItem | item.version + 固定 version_id | T03,T06 |
| budget.reconcile | BudgetReconcile | O | M1 * | Reservation | reservation.version + 指定明细 | T08,T10 |
| approval.revoke | ApprovalRevoke | O | M1 * | Approval | approval.version | T10,T13,T18 |
| schedule.revise | ScheduleRevise | O | M3 | Schedule | schedule.version | T20 |
| schedule.state | ScheduleState | O | M3 | Schedule | schedule.version | T20 |
| identity.create | IdentityCreate | O | M4 | 新长期身份 | null，协调席唯一 | T25 |
| identity.revise | IdentityRevise | O | M4 | 长期身份 | 身份版本，协调席唯一 | T25 |
| space.contact | SpaceContact | O | M4 | 空间接收人 | 空间版本，空值取消 | T25 |
| participation.bind | ParticipationBind | O | M4 | 项目参与关系 | 执行身份版本，项目一致 | T25 |
| participation.revoke | ParticipationRevoke | O | M4 | 项目参与关系 | 参与版本，永久撤销 | T25 |
| connection.register | ConnectionRegister | O | M4 | 模型连接 | null，本机策略摘要 | T26 |
| connection.probe | ConnectionProbe | O | M4 * | 连接探测 | 连接版本，逐次计量 | T26 |
| connection.revoke | ConnectionRevoke | O | M4 | 撤销连接 | 连接版本，停止在途请求 | T26 |
| identity.route | IdentityRoute | O | M4 | 主备模型 | 身份版本，探测通过 | T26 |
| conversation.open | ConversationOpen | O | M4 | 身份私聊 | null，可用额度和材料范围 | T27 |
| conversation.draft | ConversationDraft | O | M4 | 未发送草稿 | 会话版本，仅本地 | T27 |
| turn.request | TurnRequest | O | M4 * | 请求回复 | 会话、身份与连接版本 | T27 |
| turn.cancel | TurnCancel | O | M4 | 中止回复 | 调用版本，保留占额 | T27 |
| conversation.handoff | ConversationHandoff | O | M4 | 转为委托草稿 | 会话版本和本会话已完成轮次 | T27 |
| account.configure | ModelAllowance | O | M4 | 共享模型额度 | 首次为空，之后为账户版本 | T26 |
| connection.configure | ConnectionConfigure | O | M4 | 管理模型连接 | 首次为空，之后为连接版本 | T26 |
| intake.open | IntakeOpen | O | M4 | 新委托 | 空 | T28 |
| proposal.create | ProposalCreate | O | M4 | 新委托与首版 | 空 | T28 |
| intake.save | IntakeSave | O | M4 | 委托草稿 | 委托版本 | T28 |
| proposal.submit | ProposalSubmit | O | M4 | 送审版本 | 委托版本、上一版摘要 | T28 |
| intake.plan | IntakePlan | O | M4 * | 规划请求 | 委托版本、发送范围摘要 | T29 |
| intake.cancel | IntakeCancel | O | M4 | 规划请求 | 轮次版本 | T29 |
| proposal.return | ProposalReturn | O | M4 | 退回意见 | 方案、委托与摘要 | T30 |
| proposal.expire | ProposalExpire | O | M4 | 方案过期 | 方案、委托与摘要 | T30 |
| proposal.approve_apply | ProposalApprove | O | M4 | 建项或追加回执 | 方案、委托、项目与图基线 | T30 |
| delivery.decide | DeliveryDecision | O | M4 | 交付验收、返工或停止 | 交付版本与证据摘要 | T32 |
| mandate.configure | MandateConfigure | O | M4 | 项目负责人、权重与协调范围 | 新建 null，更新责任版本 | T42 |
| participation.role | ParticipationRole | O | M4 | 项目内分工 | 参与关系版本 | T42 |
| participation.reader | ParticipationReader | O | M4 | 显式建立项目只读身份 | 项目版本 | T44 |
| facet.index | FacetIndex | O | M4 | 已接受来源的分类与适用范围 | 知识版本号 | T44 |
| disclosure.grant | DisclosureGrant | O | M4 | 定向用途与期限 | 来源分类版本 | T44 |
| disclosure.revoke | DisclosureRevoke | O | M4 | 收回定向共享 | 定向授权版本 | T44 |
| retrieval.freeze | RetrievalFreeze | O | M4 | 按项目和身份固定可见片段 | null，读取当前授权 | T44 |
| recipe.propose | RecipePropose | O | M4 | 签收任务提议技能版本 | 任务版本 | T45 |
| recipe.check | RecipeCheck | O | M4 | 隔离检查并启用 | 待检版本 | T45 |
| recipe.rollback | RecipeRollback | O | M4 | 回退已检查版本 | 活动版本 | T45 |
| recipe.license | RecipeLicense | O | M4 | 项目内技能可见与调用范围 | 新建 null，更新授权版本 | T45 |
| recipe.invoke | RecipeInvoke | O | M4 | 本项目材料调用固定技能 | 授权版本 | T45 |
| signal.consult | SignalConsult | O | M4 | 协调者按授权摘要比较时序 | 冲突版本与连接版本 | T46 |
| signal.decide | SignalDecide | O | M4 | 维持现状或批准顺序 | 冲突版本与资源水位 | T46 |

- 创建主资源版本为 null，仍锁父级并重验。新建配置通过空 ID 区分，更新版本必填。仅紧急停止允许空版本，恢复必须带当前控制版本。额外验收条件由后端强制，Schema 扩展只描述规则。
- `knowledge.propose` 首次为空版本、空 item_id、基线 0。更新检查条目 version 与 accepted_revision。审查的 version_id 指提议版本，外层版本指条目。批准、预算、派生和任务命令不能越过当前策略上限。
- `graph.revise` 首次可为项目版本 1、图 0、标准版本 1。新节点用 client_ref，边和条目映射每端只允许 client_ref 或 task_id。回执返回映射。new_input_confirmed 为真仅 owner 可提交，且必须能证明输入或依赖确实改变。运行主体不得通过改图削弱标准。Mapping.targets=[] 仅表示 owner 显式解除既有责任，需要理由，不能存入 GraphView。新目标、漏写或无权时不得自动退回。R 改图需 owner 配置规划用途及当前任务范围的 graph.revise 授权，仅限未映射且无后继的规划叶节点完成提案并原子移除自身，当前 Task 和 Run 同时 cancelled，回执可查，不得再 finish。
- `task.control` 对未终态支持 block、retry、cancel。retry 仅解除已经消失的阻塞并重新进入 pending 校验。failed 和 cancelled 的重做须另建后继。不能靠 retry 清空未知动作、绕开确认或复活旧票。
- `task.delegate` 用父 Task.version，另验当前图和标准。assignment 必须与 child_spec.assigned_agent_id 一致，resume_spec.supersedes_id 必须是父 ID。allocations 指既有授权范围内的此次分配，已分给子身份的额度只能在其范围内使用，不得二次划拨。
- `run.reconcile` 锁 case_id 对应的对账单及 items 中逐项版本，未列事项保持原状。确证必须有非空、可核实证据。request_reapproval 只可列已确证未发生、无其他未决发送的尝试，默认传空数组。`budget.reconcile` 按预留及明细另行处理，不能用动作结果替代账单。
- `schedule.create` 和 `schedule.revise` 固定项目、模板任务版本、时区与规则。五段 cron 先验结构，再按分钟、小时、日、月、星期校验取值和正步长。日与星期同时受限时取并集。时区必须能在当前时区库解析，无可达下一时刻的表达式拒绝。服务端计算 next_at，停用为 null。`schedule.state` 仅改变启停，重开从当前时刻之后算起。全局暂停保留原时点供恢复时按错过策略处理。发生记录只追加，含 schedule_revision 和 covered_until。仅冻结同项目、已成功、无边、无映射且无未决动作的独立任务。触发时经受控内部改图命令追加独立实例。已有在途或不能证明旧成果等价则不改图、保留水位。输入或期限失效暂停该计划。见[部署与恢复](08-Deployment.md)。

## 3　HTTP 操作清单

| 方法 | 路径 | operationId | 主体 | JSON 请求 | 成功响应 |
|---|---|---|---|---|---|
| POST | /session/pair | pairOwner | 一次性材料 | Pair | 204 + Cookie |
| GET | /session/csrf | getCsrf | O | — | Csrf |
| POST | /commands | submitCommand | O/R | Command | CommandResult |
| POST | /preview | previewCommand | O/R | Command | Preview |
| GET | /resources/{kind} | listResources | O | — | ResourcePage |
| GET | /resources/{kind}/{id} | getResource | O | — | Resource |
| GET | /snapshot | getSnapshot | O | — | SnapshotView |
| GET | /events | streamEvents | O | — | SSE Event |
| POST | /artifact/import | importArtifact | O | ArtifactImport | ArtifactRef |
| GET | /artifact/{id}/content | getArtifactContent | O | — | bytes |
| POST | /worker/bootstrap | bootstrapWorker | 一次性材料 | Bootstrap | WorkerCredential |
| POST | /worker/claim | claimWorker | W | Claim | ClaimResult |
| POST | /worker/exchange | exchangeWorker | W | Exchange | RunCredential |
| GET | /worker/receipts/{id} | getReceipt | W | — | Receipt |
| GET | /worker/lease | readLease | R | — | RunLease |
| GET | /worker/context/{id} | getContext | R | — | ContextBundle |
| GET | /worker/messages | getMessages | R | — | Inbox |
| GET | /worker/evidence/{id} | getEvidence | R/E | — | bytes |
| POST | /worker/heartbeat | heartbeatWorker | R | Heartbeat | HeartbeatResult |
| POST | /worker/artifact | artifactWorker | R | ArtifactUpload | ArtifactRef |
| POST | /worker/effect | effectWorker | R | Effect | CommandResult |
| POST | /worker/finish | finishWorker | R | Finish | CommandResult |
| GET | /reviews/{review_id}/evidence/{id} | readReviewEvidence | O | — | bytes |
| GET | /worker/targets/{target_kind}/{id} | getWriteBaseline | R | — | WriteBaseline |
| GET | /identities/{identity_id}/projects/{project_id}/materials | getIdentityMaterials | O | — | IdentityMaterials |
| GET | /dialogue/gateway | getDialogueGateway | O | — | DialogueGateway |
| GET | /identities/{identity_id}/conversations/{conversation_id} | getConversation | O | — | ConversationHistory |
| GET | /models | getModelDirectory | O | — | ModelDirectory |
| POST | /models/native | addNativeCredential | O | KeyPrompt | KeyHandle |
| GET | /intakes/{intake_id} | getIntake | O | — | IntakeDetail |
| GET | /intakes/{intake_id}/quote/{connection_id} | getPlanningQuote | O | — | PlanningQuote |
| GET | /portfolio | getPortfolio | O | — | Portfolio |

M4 新增的只读视图仅接受所有者会话，其余表内路径从 M1 开放，分支和资源服从阶段。请求头的 1.6.0 为字符串，幂等键采用客户端生成的小写 UUID。所有持久业务 POST 及领取、心跳、上传都要求 Idempotency-Key。preview 只读，pair、bootstrap 消费一次性材料，exchange 轮换凭证，四者不用通用命令响应缓存。配对或引导成功后响应丢失时需新的受控引导，不能重放秘密。还原备份时所有既有身份材料作废。

**重传与冲突。** 同一主体、同键、同一规范化请求仅执行一次，授权仍有效时返回原回执。摘要包括操作与路由、作用域、稳定执行身份、命令类型、版本和载荷，不包括原凭证。异体 409。已失效的业务票不得凭同键获取旧敏感响应。Worker 使用有效登记凭证和原 UUID 查询 receipts，只返回脱敏提交状态。声明成功的业务变化须有原子回执，缺失记录不代表外部未执行。

**返回与错误。** 变更返回主资源及 version、一组 changed_refs、id_map、最后提交游标 cursor 和 refresh_required。多资源过大则明确标记刷新范围，不能静默丢失。预览返回 issues 与 affected，不写领域事实、不预留、不分配正式 ID，提交重新验证。拒绝返回 Error，含 code、message、trace_id、retryable、issues 和仅对有权限者可见的 current_version。字段错误用 JSON Pointer 与规则名。400 为请求编码或契约不符，401 无有效身份，403 缺权，404 隐藏或不存在，409 冲突，410 读游标失效，422 业务规则不满足，429 资源暂满，501 能力未开放，503 依赖不可用。精确码见 openapi.json 的 x-error-map。429/503 可带 Retry-After，未经核对的写入不能直接重试。

## 4　运行桥接和审批

1. bootstrap 必须校验本地一次性登记材料。W 以非空 runtime_ids 领取。ClaimResult.lease 为 null 或仅含 claim_id、run_id、fence、lease_until。空领取重试同键仍为空，新轮询换键。W 凭有效 claim_id 换运行票，换票不续租。旧票立即失效，不能把明文凭证存入普通响应表。
2. R 经 GET /worker/lease 取任务正文和当前版本，project_version、task_version 反映领取后的资源，graph 仅在有完整项目读权限时返回。旧版本冲突重读，旧输入失效即拒绝。上下文 id 必须是当前输入快照。消息按授权收件范围取游标，证据按 id、kind、version 与清单逐项比对。读取原始文件与上传都检查授权和实际字节散列。
3. 心跳仅续当前领取。到期条件为数据库当前时刻大于或等于 lease_until。每次真实续租用独立键，续租后可换新票。finish 必须带运行 ID、fence 和结果，用量空为未上报。yielded 只能由委派、动作提案或可信网关确认专门派发段完成的内核转换产生，不能由普通 finish 自报。
4. POST /worker/effect 只接收 `run_id, fence, slot, action`。M1 只允许已登记、mode=simulated 且目标 local-simulator 的固定测试动作。M2 live 的 params 在通用边界为对象，还须按已固定的 params_schema_id 二次严格校验，拒绝未知字段和工具版本变化。真实模型和宿主调用先通过 M2-03a 的出域和成本检查。
5. 可信网关解析并冻结账户、工具修订、内容版本、实际目标、用途、上限、风险和策略。Kernel 构造 ApprovalObject，拒绝重复 JSON 键，先做类型及默认值处理，按照 [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785.html) 规范化，计算 UTF-8 字节的 SHA-256，采用 64 个小写十六进制字符。执行前取冻结内容重新核验，再一次性消费。规范化不证明参数本身安全，也不替代[执行前授权核验](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)。
6. 相同业务动作沿谱系复用 intent_id。新的批准和预留不会改变意图。网关内部使用 EffectSettlement 回报每个 attempt_id 的证据。不能由 Worker 声明成功、变更可信目标或指令网关重放。默认禁发任何未明操作。完整流程见[执行域](subsystems/05-Execution.md)。

### 4.1　执行所需的版本与权限

- R 在当前项目对可见的 team 或 knowledge_item 用 GET /worker/targets/{target_kind}/{id} 读取 WriteBaseline。分别检查 team.member 或 knowledge.propose 以及对象可见性。返回 version，知识还给 accepted_revision。它们分别填 expected_version 和 base_revision。无授权或不认识的 ID 不泄露正文或存在性。W、E、dispatch 段不开放。提交仍重验。
- RunLease 的 binding 固定实际 spec 与修订、技能、策略、工具参数定义和运行时及模型修订。runtime_id 和 model_id 按外层实际选择，备用切换须有新绑定。上下文按当次票读取。input_manifest_hash 和 SnapshotManifest.manifest_hash 必须相等，ContextBundle 的 input_evidence 逐项给出文件和知识正文散列。required_inputs 是完整清单的子集。checkpoint_refs 仅含原执行已经授权且当前仍可读取的材料。拒绝无授权引用，不透传凭证。
- work 和 resume 是业务段。dispatch 由登记时经本机受控流程确认为 gateway 的 Worker 领取，普通 worker.register 只能得到 business。派发票无普通业务动作，只有受限租约与心跳，另由可信网关内部通道消费冻结授权及结算。派发不运行适配器、不下发原任务正文。正常确认后由 Kernel 提交 yielded 及新恢复点，后续 resume 收集业务成果。未发生为 failed，未核实为 unknown，均先阻塞。
- ApprovalObject.account_refs 在该字段中只接受 kind=budget，version 特指费用归属叶账户 config_revision，每单位一项。tool_binding_hash 绑定其余约束账户与祖先配置、工具修订、定价、实际出域及授权范围代次。预留引起余额变化不改批准内容。未消费即失效或被拒的申请没有发送尝试，不能通过 run.reconcile 重开。由 owner 显式修订后继，仍核原意图和累计次数。失败后重批沿用同一 intent_id，核对单 items 的 intent_id 取自 AttemptView，expected_version 取该次尝试 version。遭遇过期或重复申请先查现存批准，不能另起业务意图。
- 同键查账不得在两个主体间混淆。运行写入采用 Worker 与 Run 的稳定执行身份，Worker 的回执索引以 (worker_id, Idempotency-Key) 唯一关联该身份及 command_id。跨 Run 复用同键返回冲突。响应丢失、失租和原业务票注销后仍须核登记权限。回执只能报告已证明的提交或回滚，未知返回查无可用记录。

### 4.2　证据如何到达评审者

ReviewRequest 的 graph_revision、criteria_version、input_manifest_hash 和 manifest_hash 分别锁定图、标准、输入和候选交付。required_checks 由服务器按冻结的本地检查及目标条目生成有唯一键的清单。local. 前缀为系统保留，任务本地键从 local.1 递增，随后是按键排序的目标条目。criteria 按相同次序只取 text。ReviewSubmit.checks 和 ReviewView.checks 按键记录非空 Evidence 数组。PASS 覆盖全部必需键且没有重复键、未知键，FAIL 指明至少一个失败键和反证。顶层 evidence 为去重并集，abstain 可为空。静态结构不能证明覆盖相等，提交时须按指派、内容和当前可用性复核。

owner 在有效人审指派下用 GET /reviews/{review_id}/evidence/{id} 加必需查询参数 kind、version 读取该轮获准证据。V 使用 E 票读 /worker/evidence/{id}。可信检查器通过受限内部登记把新报告绑定 review_id、检查键与规则修订，作为本轮派生证据附加，不反向修改候选清单。自审、猜测证据 ID、读取已过期分配均拒绝。已有读取权不产生签收权。

## 5　读模型与断线恢复

`Resource` 是按 kind 鉴别的联合类型。当前的 49 个资源种类为 spaces、missions、projects、teams、agents、agent_specs、templates、graphs、tasks、runs、decisions、reviews、messages、knowledge、knowledge_versions、snapshots、artifacts、budgets、approvals、effects、reconciliations、reservations、capabilities、grants、workers、system、health、outbox、schedules、occurrences、delegations、blackboard、identities、participations、model_accounts、connections、conversations、turns、intakes、proposals、applications、mandates、facets、disclosures、retrievals、recipes、licenses、invocations、signals。API 路径使用复数资源名，事件及引用使用 Ref.kind 中的实体名。owner 资源按授权范围读取，列表按 created_at 与稳定 ID 排序，cursor 绑定查询条件和授权代次。limit 默认 50，最大 200。受控文件与检索内容不能通过通用事件披露。

`GET /snapshot` 首次在同一一致读中确定投影、scope、view_id、as_of_cursor。临时固定各页内容及顺序，后续用原 view_id 和 next_cursor 作为 cursor，逐页重验身份。最后一页 next_cursor 为空，coverage 说明完整性。撤权即清空旧缓存，视图过期返回 410 重建，不能用新事务中不同时间的分页拼成同一快照。Run 的 snapshot_id 不参与 UI 翻页。

`GET /events` 用支持自定义请求头的流式客户端读取。SSE 帧 id 为 seq，event 为 type，data 解析为 schema_version=2 的 Event。心跳注释不推进游标。通知按引用局部刷新，不能依靠 payload 重建外部执行。客户端保存最后已应用序号，重连时通过 Last-Event-ID 续读，按 event_id 幂等消费。权限过滤造成的跳号不等于服务端记录丢失。明确 410 时丢弃不完整投影并重新同步。断线标陈旧。保留窗与重试上限由本地策略管理，清理通知缓存不能删除审计事实。

## 6　内部 SPI 与研究导出

| 调用约定 | 合同与守卫 |
|---|---|
| PlanningPolicy.propose(PlanningSnapshot) → PlanProposal | 纯提案。kind=revise 才能带 GraphRevise，其他为 clarify、wait、stop |
| Composition.resolve(task, spec, registry, probes, grants) → BindingOption[] | 固定实际修订和拒绝原因。调度器另取输入清单、排除条件与成本，组成 Candidate。快照尚不可构造时仅排除项允许 snapshot_id=null |
| DecisionPolicy.choose(Candidate[], DecisionSnapshot) → Decision | 单任务只选可行组合。调度循环按 score600 等全局规则比较任务，Kernel 重验并保存选择与排除原因 |
| RuntimeAdapter.probe(config_ref) → Capabilities | 明确 can_cancel、can_resume、可计量单位与实际环境。无许可不得做付费探测 |
| RuntimeAdapter.execute(RunLease, Gateway, cancellation) → RunResult 或受控交还 | 上下文由 Gateway.read_context 获取。动作提案和委派交还控制权，不再重复 finish |
| Gateway.command / store_artifact / propose_effect | 分别用 Command、ArtifactUpload、Effect。返回 CommandResult 或 ArtifactRef。运行时不得直接获得外部写入凭据 |
| RuntimeAdapter.cancel(RunLease) | 异步请求停止并报告观察事实，不能强制宣称在途效果已撤销 |
| VerificationPolicy.review(ReviewRequest) → ReviewSubmit | 仅指定检查器可走内部 V。独立人审走 O，校验目标而非旧作者票据 |

M1-10b 至少提供本地 owner 可用的只读导出。由受控本地服务按指定范围和快照流式生成 JSON Lines，每行通过 ExportRow，旁表按 decision_key 关联候选、授权范围摘要、排除理由、资源分配和验证证据。控制 CLI 不能直接写库。导出标明 schema_version、mode、环境和缺失值，未测的 hidden_pass、queue_ms、verification_ms 为 null。仅提供脱敏 ID 和必要散列。真实外部发送或研究数据共享不在导出权限内。

导出使用本地控制服务的内部端口 `export_decisions(owner_session, project_ids, view_id, as_of_cursor, mode)`。CLI 通过受限的本地进程间通信请求该端口，不增加公开 HTTP 路由。服务端逐项目验证范围、视图水位及当前读取权，拒绝空范围、权限不足和混合模式。主表为 decisions.jsonl，候选与证据明细按 decision_key 分文件关联，环境、行数、水位和文件散列写入独立 manifest。每批重验权限，终止、超限、视图失效或撤权时不发布半成品。T15 需验证正常导出、撤权中断及所有明细均能回连主表。

## 7　测试材料与兼容性

[结构样例](../examples/schema-cases.json)按 definition 校验。accept/ 和 reject/ 是 32 条命令逐一正负样例，view/ 为各投影的形状，C01–C16 为基线薄弱处的修订回归。样例 UUID 是局部占位，并不代表已建库的执行序列。日期格式、可空分支和禁止多余字段由校验器验证。实际历法、预算、跨实体授权、证据内容、并发提交、MCP 的参数二次校验和图结构仍需应用测试。

## 8　总协调者私聊内的委托

- `intake.open` 和 `proposal.create` 接受当前所有者与总协调者的私聊来源。直接发起时 `prepared_at` 为 null，携带 `thread_version`，可引用已完成的 `source_turn_id`。兼容原有带时间戳的委托草稿。详情和拟案预览仍限所有者会话读取。
- 指定 `draft.target` 表示只向一个已有项目追加。保存后不能把它切换到其他项目或转为建项。旧任务依赖与目标映射由本机选择，模型只接收经过预览的规划内容。每次 `intake.plan` 仅对应一次获准的请求。
- `proposal.approve_apply` 必须匹配最新版本、原始方案摘要、基线及图修订。追加时还须回传相同的 `target_id`。有本地执行上限差额时，须单独确认并逐项回传 `budget_changes`。预览不发布文件或团队。重复提交沿用原幂等键，只返回原回执。同项目并发修改须核对最新基线并重新送审。
- 回执 `applications.operation` 为 `create` 或 `append`，缺省时按旧版建项处理。已批准、已执行、已验收分别展示。完整交互见[委托操作与复测](M4-Planning.md)。
