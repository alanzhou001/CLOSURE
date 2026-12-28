# 03　PostgreSQL 数据模型与一致性约束

v1.1.1 是迁移规格，实际 Alembic 迁移和回滚测试属于 M0-02。下表按不变量分组。各行列出影响协议与约束的字段，通用元数据按第一节补齐。组件名称表示规则归属，持久写入始终通过 Kernel。

## 1　通用约束

- 独立实体主键 id 为服务端 UUID。复合键和单例单列说明。每行记录 created_at，变更实体有 updated_at 和从 1 递增的 bigint version。图与接受头可从修订 0 表示尚无版本。时间用 UTC timestamptz，金额和计数为非负整数。传输时不得超出契约整数范围。
- 所有跨表关系使用外键与限制删除。历史以追加版本、撤销时间、终态或 tombstone 保留。多态引用通过主体和范围目录或受约束的分表关系校验实际实体，不能仅保存无校验 UUID。状态字段用 CHECK 限定枚举，实际边和权限由 Kernel 再检查。
- JSONB 列必须在写入前通过相应 Schema 或有版本的内部类型。内部私有正文和外发参数采用受限内容引用，任何凭证原文不得进入数据库、命令回执、事件、调试日志或导出。Agent 私有 Session 只存不透明引用和恢复条件。
- 实体版本、内容修订、尝试号、授权代次、事件水位分别递增。GraphView 和版本历史的资源 UUID 由父实体或单独分配的 read_id 承载，不能把修订号冒充 UUID。

## 2　目标、结构和规划

| 表 | 核心字段 | 事务约束 |
|---|---|---|
| principals / scopes | id, kind, entity_id, parent_scope_id, auth_epoch | 主体及范围目录分表，目录 id 直接复用对应实体 UUID，按 kind 和实际对象联合核验。系统初始化分配 global 和 owner 的固定 ID |
| spaces | name, state, steward_id | 负责人只协调，无新增权限 |
| missions | space_id, first_project_id, objective, criteria_version, deadline, state | 同一事务创建首项目。复合外键 first_project_id 和本 Mission ID 指向本 Mission 的项目，延迟至提交校验 |
| mission_criteria | mission_id, criteria_version, key, text | 三元主键。每个版本至少一项，内容不可覆盖 |
| projects | mission_id, name, state, graph_revision, knowledge_epoch, no_progress_count, stop_reason | project.id 与 mission_id 联合唯一。改名只增加资源版本 |
| teams / team_members | team.project_id, name, steward_id, state。成员有 team_id, agent_id, role, joined_at, left_at | 未退出时 team_id 与 agent_id 唯一。退出及撤销负责人同事务 |
| graph_revisions | project_id, revision, base_revision, criteria_version, proposal, actor_id | 项目与修订号为主键。保存已解析映射和原提案引用。首图修订 1 |
| tasks | project_id, created_revision, supersedes_id, lineage_id, work_unit_id, objective, criteria, criteria_version, required_inputs, required_tool_ids, assigned_agent_id, model_override_id, priority, deadline, max_attempts, iteration, state, stale, blocked_reason, ready_since, eligible_wait_seconds | 任务与项目联合唯一。替代限同项目，无环且不删除历史。blocked 必有原因。一次性模型覆盖另记消费 Run |
| graph_nodes | project_id, revision, task_id, source_revision, review_id, equivalence_hash | 前三列为主键，同时关联同项目的 Task 和图修订。后三项仅在等价沿用时成组填入，关联递推来源 |
| graph_edges | project_id, revision, from_task_id, to_task_id | 四元主键，双端复合外键到同图节点，禁止自环，整图验环 |
| criterion_targets | mission_id, criteria_version, criterion_key, project_id, revision, task_id | 全列唯一，分别引用当前图节点、项目所属 Mission 和对应标准。新图全量提供本项目映射 |
| mission_binding_obligations | mission_id, criteria_version, criterion_key, project_id, status, confirmed_graph_revision, released_by, reason | 前四列唯一。保留每个条目的原责任项目。待重新映射 pending、已映射 mapped、明确解除 released。与 criterion_targets 及负责人的决定同事务 |
| planning_rounds | lineage_id, round_no, trigger_key, base_revision, before_refs, proposal, status, after_refs, stop_reason | 谱系内轮号及触发键分别唯一。进展只结算一次 |
| work_units / execution_rounds | lineage_id, accepted_input_hash, confirmed_by, max_attempts。轮次含 work_unit_id, round_no, started_at, segment_count, elapsed_ms, max_resume_segments, max_auto_seconds | 同目标同版同工作单元累计，显式换输入才新建工作单元。轮次从首次领取计。segment_count 含首段，续段数为 segment_count−1，不按创建 Run 次数计 |
| delegations | parent_task_id, parent_run_id, child_task_id, resume_task_id, graph_revision, checkpoint_ref, state, released_at | 来源 Run 和恢复点唯一。唤醒按 delegation_id、目标修订唯一，后继与子同项目 |

## 3　组合、调度和执行

| 表 | 核心字段 | 约束与恢复 |
|---|---|---|
| agents | kind, state, parent_id, root_id, depth, home_project_id, current_spec_id, expires_at | 根深度 0。子身份由运行票确定父。spec 归属须匹配 |
| agent_specs / templates | agent_id, revision, spec。模板另存 name, revision, spec | 每身份的 revision 唯一，不可变。模板无运行身份 |
| capabilities / capability_revisions | alias, kind, current_revision, enabled, mode。修订存 capability_id, revision, config_ref, schema_ref, price_ref, content_hash | 别名按模式与种类唯一。修订复合键唯一，不覆盖旧配置。config_ref 为目录键 |
| capability_probes / run_bindings | 探测有 capability_id, revision, environment_ref, result, observed_at, expires_at。绑定有 run_id, binding, probe_ids, revisions, limits, overrides, source | 当前授权及修订匹配才可用。每 Run 一份冻结清单 |
| sessions | agent_id, runtime_id, opaque_ref, policy_version, input_hash, expires_at | 失效后不复用。不能从会话恢复出全局执行资格 |
| decisions | task_id, batch_id, graph_revision, policy_version, candidates, chosen, estimate, price_version, reason, input_versions | 候选按 Decision 保存。无可行解时 chosen 为空，保留排除原因 |
| runs | task_id, decision_id, segment_kind, recovery_point_id, dispatch_intent_id, agent_id, spec_id, runtime_id, model_id, snapshot_id, attempt, execution_round_id, worker_id, fence, state, lease_until, heartbeat_at, execution_epoch, stop_requested, usage, result_refs, error_code | task_id 与 attempt 唯一。排队尚无执行轮可以为空。每 Task 最多一个 queued 或 running。终态不改写 |
| workers / claims | Worker 有 trust_class、受控登记依据、项目、运行能力、credential_epoch、expires_at、enabled、last_seen。领取有 id, worker_id, run_id, fence, instance_epoch, execution_epoch, token_epoch, lease_until, revoked_at | 每 Run 最多一次领取。票据验证信息不含票据原文。有效期以当前 Run 为准 |
| messages | project_id, sender_id, recipient_id, channel, body, refs, reply_to, commit_seq | 直接收件人和频道恰有一项。按提交序和 ID 翻页，重放不重复投递 |
| quotas | scope_id, kind, limit_value, active_count, cumulative_count | 作用域与类别唯一，根到叶加锁。归档不减项目累计数 |

## 4　知识、证明和评审

| 表 | 核心字段 | 约束与恢复 |
|---|---|---|
| knowledge_items | project_id, owner_agent_id, session_id, visibility, head_accepted_id, next_revision | 保存来源项目，私有和会话范围核所有者。头必须引用本条目的已接受版本 |
| knowledge_versions | item_id, revision, base_revision, status, body_ref, sha256, provenance, author_id, author_run_id, reviewer_id, owner_global_consent | 条目与提议序号唯一。内容引用版本不随评审或分享变化。评审与分享推进所属 item.version。Run 提议需可追溯作者与 Run |
| knowledge_shares | id, version_id, target_project_id, purpose, auth_epoch, expires_at, revoked_at, actor_id | 每版本与目标至多一个未撤回关系。过期先闭合旧关系再重开 |
| retrievals | snapshot_id, query_summary, scope_hash, hit_refs, selected_refs, coverage, cutoff_reason | 授权后检索。保留覆盖，不输出敏感查询全文 |
| artifacts | project_id, run_id, sha256, size, mime, relative_path, source, provenance, tombstoned_at | owner 导入时 run_id 为空且来源必填，运行产物限定本项目。物理散列去重不合并读权 |
| snapshots | project_id, graph_revision, knowledge_epoch, global_epoch, policy_version, criteria_version, spec_id, manifest, manifest_hash, coverage, token_limit | 不可变输入清单，绑定授权与版本 |
| snapshot_refs | snapshot_id, knowledge_version_id, artifact_id, binding_kind, source_version, sha256, share_id, auth_epoch | 两来源列 XOR。head 校验接受头，shared 要求匹配版本与目标的有效分享，artifact 校验内容。各自外键和非空部分索引，另按 snapshot_id 与目标唯一 |
| invalidations | snapshot_id, cause_event_id, reason, affected_scope, invalidated_at | 快照与原因事件唯一，不能改写原 manifest。即时读检查与异步扫描配合 |
| verification_jobs | task_id, target_run_id, snapshot_id, graph_revision, criteria_version, policy_version, input_manifest_hash, manifest_hash, frozen_evidence, required_checks, state, deadline, slot_until, invalidation_reason | 唯一候选工作。等待人选、超时和恢复可审计，不占执行槽 |
| reviews | job_id, task_id, target_run_id, snapshot_id, graph_revision, criteria_version, manifest_hash, reviewer_id, reviewer_kind, round_no, policy_version, status, evidence, checks, reason | 每 job 最多一个 pending，轮号唯一，指派后不可换人改写 |
| check_reports / acceptance_proofs | 报告有 review_id, rule_revision, criterion_key, actual_ref, expected_ref, sha256。证明有 project_id, task_id, graph_revision, criteria_version, criterion_key, review_id, source_proof_id, evidence_refs, invalidated_at | 每个现行目标可回查同版审核与原始清单。等价沿用另建证明，不改旧 PASS |

## 5　授权、费用和效果

| 表 | 核心字段 | 约束与恢复 |
|---|---|---|
| grants | principal_id, scope_id, capability_id, actions, expires_at, revoked_at, policy_version | 主体、范围、能力的有效元组唯一，撤销递增授权代次。组队不创建记录 |
| budget_accounts | mode, scope_id, parent_id, unit, config_revision, limit_amount, reserved, settled, earmarked, frozen | mode、scope_id、unit 唯一。范围目录决定 kind。记录超额可见，不得负冲已发生费用 |
| budget_allocations | from_account_id, to_account_id, cap, unused, delegated_by, closed_at | 同单位、同模式，祖先无环。划拨减父可分配，归还不重复增资 |
| reservations / reservation_details | 汇总有 run_id, account_id, amount, state, actual。明细有 reservation_id, charge_id, operation_key, intent_id, attempt_id, amount, actual, status, evidence | 每 Run 每账户一份汇总，明细按 reservation_id、charge_id 唯一。unknown 占额不释放，未计量与零分开 |
| budget_entries | account_id, reservation_id, detail_id, charge_id, operation_key, kind, delta, unit, counterparty | 不可变，账户与操作键唯一。delta 允许带符号，汇总不得为负。财务统计只看全局层 |
| effects | intent_id, lineage_id, slot, occurrence_no, proposed_run_id, mode, scope_id, payload_ref, business_fingerprint, provider_key, state | intent_id 为主键。谱系、槽位、明确新增序号唯一，续段继承。旧意图未清禁止另开替代 |
| approvals | intent_id, revision, reapproval_of_attempt_id, action_ref, action_digest, target_summary, scope_id, risk, budget_cap, policy_version, expires_at, status, requested_by, decided_by, consumed_by | 摘要对应不可变授权对象。消费时比较版本、状态和时钟，consumed_by 绑定一个尝试 |
| effect_attempts | intent_id, run_id, approval_id, state, provider_ref, dispatch_at, result_at, evidence | 一份批准最多一次派发，每意图最多一个 dispatching 或 unknown。状态投影按回执与核对事实更新 |
| recovery_points | task_id, source_run_id, intent_id, execution_round_id, reason, checkpoint_ref, resume_seq, resumed_run_id, consumed_at, state | 每个源段和后续用途只建一个恢复点。claim 才消费，queued 取消可重新排队，未决前不得自动派发 |
| reconciliation_cases / findings | 对账单有 run_id, state, unresolved_count。结论有 case_id, attempt_id, actor_id, outcome, evidence, reason, created_at | 单 Run 一份对账单，按发送逐条追加。已确证不能回写为未决。费用独立关联 |
| recovery_facts | restore_id, source, provider_receipt_key, scope_id, target_hash, observed_at, evidence, matched_intent_id, resolution | 还原缺口用独立台账。来源与回执键去重，未匹配时禁发，无原 Run 也能保留证据 |
| recovery_freezes | restore_id, scope_id, account_id, target_hash, start_at, end_at, status, resolved_by, evidence | 对还原后的范围先冻结，按未决事实与账单分别解除。无旧 Run 时按范围查禁发 |
| charge_records | charge_id, run_id, call_key, unit, mode, price_revision, cap, actual, state, receipt_ref | 一次调用每单位一个稳定标识。执行端登记、委派交还、超时和终结共用，禁止重复扣款 |

**结算规则。** 账户配置变更递增 config_revision，余额变化只递增实体 version。批准对象的 account_refs 每个单位固定一个费用归属叶账户和配置修订，其他限额与权限路径记入绑定摘要。每个祖先账户的分录使用同一 charge_id 和按阶段区分的 operation_key。锁内由 charge_id 找齐所有账户，核对主明细与当前预留版本，逐层同额补差，只有一份全局费用。实际调用的可信计量可以先于 finish 落库，yielded、取消和失租也必须结清已知费用。空上报、旧票和超时都不授权释放未知额度。

**恢复规则。** work 无恢复点。dispatch、resume 都先绑定恢复点和原执行轮。派发段仅限受控 gateway 领取，dispatch_intent_id 必须匹配已批意图。恢复点与候选 Run 的有效绑定在同一条 claim 内从可用变为已消费，原子写 resumed_run_id。取消尚未领取的 Run 只释放排队绑定。已消费后再中断须另建有因果来源的恢复点。跨父后继时以受控委派记录证明谱系、工作单元及新图身份。恢复库先写冻结，再导入外部回执，缺失原发送记录不得虚构 Run。

## 6　控制、事件与运营

| 表 | 核心字段 | 约束与恢复 |
|---|---|---|
| system_control | paused, reason, instance_epoch, execution_epoch, global_epoch, phase, live_effects, global_scope_id, policy_version | 固定单行。串行化准入、暂停和容量变更，实例代次还原时独立更新 |
| commands | principal_id, worker_id, run_id, key, operation, request_hash, status, response, scope_id, trace_id | 主体与键唯一，响应仅存脱敏回执。凭证交换使用独立签发逻辑 |
| event_counter / events | 单行 next_seq。事件有 seq, event_id, type, actor, subject, scope_id, trace_id, causation_id, payload, ts | seq 和 event_id 分别唯一。计数行最后锁至事务提交，批次末尾为回执游标 |
| outbox / consumer_receipts | event_id, destination, attempt, available_at, delivered_at, last_error。消费者与事件对应消费回执 | 事件加目标唯一。消费回执与本地处理原子。外部写入不得由通知重放驱动 |
| owner_sessions | owner_id, session_id, csrf_binding_ref, instance_epoch, expires_at, revoked_at | 本地配对独立建会话，吊销配对后旧游标与分批导出立即失效，凭据只保存不可逆校验值 |
| projection_views | owner_id, scope, auth_epoch, instance_epoch, as_of_cursor, projection_ref, expires_at | 一次固定只读投影，多页同水位。短时失效，与执行输入表分开 |
| schedules / schedule_revisions | project_id, current_revision, next_at, enabled。修订含 timezone, cron, misfire_policy, template_task_id, template_version, dst_policy | M3，模板与时区策略随修订冻结 |
| occurrences | schedule_id, schedule_revision, scheduled_at, task_id, state, covered_until | M3，schedule_id 与 UTC scheduled_at 唯一，保留合并覆盖区间 |

## 7　关键迁移断言

以下是目标约束片段。顺序依赖完整建表、外键和已有数据核验，不能把片段直接当成完整迁移。

```sql
ALTER TABLE snapshot_refs ADD CONSTRAINT one_source
  CHECK ((knowledge_version_id IS NULL) <> (artifact_id IS NULL));
CREATE UNIQUE INDEX snap_knowledge ON snapshot_refs(knowledge_version_id, snapshot_id)
  WHERE knowledge_version_id IS NOT NULL;
CREATE UNIQUE INDEX snap_artifact ON snapshot_refs(artifact_id, snapshot_id)
  WHERE artifact_id IS NOT NULL;
CREATE UNIQUE INDEX task_one_active ON runs(task_id)
  WHERE state IN ('queued','running');
CREATE UNIQUE INDEX one_open_send ON effect_attempts(intent_id)
  WHERE state IN ('dispatching','unknown');
CREATE UNIQUE INDEX use_approval_once ON effect_attempts(approval_id)
  WHERE approval_id IS NOT NULL;
CREATE UNIQUE INDEX active_approval ON approvals(intent_id)
  WHERE status IN ('pending','approved');
CREATE UNIQUE INDEX reapprove_attempt ON approvals(reapproval_of_attempt_id)
  WHERE reapproval_of_attempt_id IS NOT NULL;
CREATE UNIQUE INDEX worker_receipt_key ON commands(worker_id,key)
  WHERE worker_id IS NOT NULL;
CREATE UNIQUE INDEX claim_once ON claims(run_id);
CREATE UNIQUE INDEX recovery_once ON runs(recovery_point_id)
  WHERE recovery_point_id IS NOT NULL AND state IN ('queued','running');
CREATE UNIQUE INDEX charge_once ON charge_records(run_id,call_key,unit);
CREATE UNIQUE INDEX detail_once ON reservation_details(reservation_id,charge_id);
CREATE UNIQUE INDEX review_candidate ON verification_jobs(target_run_id,manifest_hash);
CREATE UNIQUE INDEX accepted_target ON acceptance_proofs
  (project_id,graph_revision,criteria_version,criterion_key,task_id)
  WHERE invalidated_at IS NULL;
CREATE UNIQUE INDEX one_pending_review ON reviews(job_id)
  WHERE status='pending';
CREATE UNIQUE INDEX open_grant ON grants(principal_id,scope_id,capability_id)
  WHERE revoked_at IS NULL;
CREATE UNIQUE INDEX current_membership ON team_members(team_id,agent_id)
  WHERE left_at IS NULL;
```

受控本机引导负责配对与撤销单个会话，以 session_id、实例代次和本机所有者权限校验，调用 Kernel 内部受限操作，记录撤销事件。不允许浏览器自报 owner，不开放匿名撤销。

每轮独立评审以 (job_id,round_no) 唯一，可信报告以 (review_id,criterion_key,rule_revision) 唯一。check_reports 与 acceptance_proofs 的 criterion_key 非空。任务本地检查用固定本地键，目标证明只按真实映射键创建，不能让本地键冒充 Mission 标准。未映射的前驱可凭独立通过的 Review 和图内有效性解锁，不产生 Mission 覆盖。审批重开若无新尝试，仅允许沿用已有申请或先经 owner 明确处理失效批准，不能以同一 attempt 无限制新建。

**验收计数。** 锁住 Mission 与受影响项目，修订时对仍存在的键继承所有未解除责任并置 pending。原项目更新本项目完整映射后变 mapped。未声明的旧责任不能消失。只有 owner 传空 targets 且说明理由才可解除该项目的对应键。对每个当前键至少有一个 mapped 项目、没有 pending，且所有 mapped 目标都有当前有效证明，方可计入。改版、撤权和证明失效同事务撤下有效性，零目标不得真空通过。

另建 tasks(project_id,state,priority,created_at)、runs(state,lease_until)、events(scope_id,seq)、outbox(delivered_at,available_at)、messages(project_id,commit_seq,id)、snapshot_refs(snapshot_id)、approvals(status,expires_at)、effect_attempts(state,dispatch_at)。过期授权重新建立前先锁定并关闭未撤回旧行。唯一索引不能替代实时授权、费用守恒或跨任务容量检查。

M0 对空库验证升级、支持的降级、迁移失败回滚与受限角色。用空工程、跨图边、错误双来源、重复活跃 Run、双消费批准和未分配审核人作失败样本。M1 在实际 PG 上验证屏障竞争。上线前将旧试验库复制至隔离目录，无法证明的历史发送只能列待核对，不能自动伪造 FK 或新 Run。备份、轮换与保留规则见 [08](08-Deployment.md)。

## 1.2.0 · 立项前的身份

迁移 0004 为每个既有执行身份各建一条 identities 和一条 participations，名字相同也保持独立。原 space.steward_id 指向项目执行者，contact_id 指向新目录的固定接收人。前者不再决定新会话路由。无接收人仍可手工建项。独立启动 `scripts/m4` 时，系统读视图的 m4 标记开启所有者目录，同时保留 M3 的调度能力。旧启动方式不启用对话。

| 约束 | 实现 |
|---|---|
| 总协调者最多一位 | 事务检查与 one_coordinator 部分唯一索引。席位不衍生权限 |
| 同一身份可以参与多个项目 | 每个项目占用不同的执行身份。one_membership 约束每对身份、项目至多一条有效关系。参与 ID 等于本地执行者 ID，不可换绑 |
| 可引用的项目知识 | 所有者按身份和项目查看该执行者能用的当前项目版本引用。逐次检查成员关系、规格范围、项目状态、上下文与读取授权。不给出材料正文 |
| 撤销关系 | active → revoked，旧票不可续用。父系受影响的工作停止，历史、未结项与其他参与关系保留。恢复工作需新执行身份及独立授权 |

旧执行者状态与个人目录互相独立。新建的项目执行者可以单独工作，需由所有者显式绑定才能作为长期身份在项目中的参与者。绑定不会把目录中的模型、会话和材料传给项目。参见[升级步骤](M4-Upgrade.md)。

## 1.4.0 · 私聊、委托与项目的关联

| 对象 | 持久化边界 |
|---|---|
| model_accounts、connections | 工作台总上限、单连接上限、授权截止时间、固定价格和凭据引用。密钥保存在库外。计量由服务端数据库和独立本地文件共同核对 |
| intakes | 委托人私有的目标、材料、问题、意见与每次修订。公开给所有者的资源视图只带状态、来源引用与摘要。完整内容走所属委托详情 |
| turns、_m2_calls | 规划轮次用 intake_id 关联委托。确认前校验发送内容和范围摘要，真实请求按 work_id 绑定账本，分别保留预算占用、Token、供应商回执与实付字段 |
| proposals | 每份委托的版本号唯一，同时只允许一份待审核方案。批准锁定委托、方案、基线、图修订与正文摘要。旧版正文和退回意见可回查 |
| applications | 同一委托和同一方案各至多一张回执。项目允许一次建项和多次追加，每个图修订最多一张。operation 缺省时兼容旧建项记录。task_ids 仅包含本批任务 |

按 `turns.intake_id → intakes.proposal_id → proposals.turn_id` 可从当前方案查到拟案轮次，历史方案按同一委托编号和版本号回查。审批回执的 `trace_id` 对应建项事务的事件顺序。通过 `task_ids` 继续查执行轮、验收和项目计量。执行器只在审批事务已提交后绑定。未批准的草稿和方案不进入项目派发，批准也不改变外部动作的单独授权要求。参见[流程与复测](M4-Planning.md)。

同一个私聊可以关联多个委托。`source.thread_version` 只在首次保存时校验并占用发起版本。显式引用原话时还验证成功轮次归属。之后的讨论不会改写已保存的方案。旧的委托意图继续按 `prepared_at` 核对。

追加目标固定项目、目标、项目版本、图修订、验收标准版本、执行身份、前置节点和可选的原标准关联。审批摘要包括会话来源、目标与额度差额。追加只加入新节点和指向新节点的边。已有责任映射保留，历史成果在验证后关联至新图修订。核验各批统计及其报告时，按本批固定的来源凭据取数，依赖链的其他材料保留在核验清单中。
