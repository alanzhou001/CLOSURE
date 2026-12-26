# 07　Verification　独立验收、证据与反馈

本域判定候选交付是否满足冻结的标准，保留可解释、可复查的验收记录。Run 返回成功只说明执行器提供了候选产物。审批决定动作是否可以执行，评审决定产物是否合格，二者不可互相替代。Verification 产生结论，Kernel 负责同一事务内的状态提交。

## 1　模块、边界与材料

| 模块 | 读入 | 产出 |
|---|---|---|
| 请求构造器 | 已成功的执行、当前图、标准版本、输入快照、输出和来源 | 不可变 ReviewRequest 与独立待审记录 |
| 指派器 | 候选检查器、身份谱系、作者和参与者、可用验证槽 | 唯一当前指派及有限证据读资格，或阻塞原因 |
| 规则检查器 | 可验证条目、指定文件和来源 | 逐条检查结果、检查器版本、观察值、预期及报告散列 |
| 人审入口 | 同一冻结清单、必需检查结果、授权的摘要与原文 | 有理由的 pass、fail 或 abstain，不能越过强制检查 |
| 反馈与回放 | 已提交评审、耗时、修订和后续独立评价 | 失败归因、建议重做范围、指标和脱敏导出，无直接发布策略权限 |

M1 使用确定性检查器或独立人审。面向模型的额外复核在真实接入受控后才可启用。仅有不同 Agent 名称、不同 Team 或不同模型不能证明独立。不能将模型内部思维过程作为验收要求。

## 2　创建与指派

**空库启动。** M1 在受控的本地策略目录登记确定性检查器、主体 ID、规则修订、允许用途、所需证据及资源上限。owner 经 `capability.configure` 选择 `kind=policy`、已登记的 config_ref 和模拟模式。选择或停用已核定规则不授予修改检查器、指定结论或冒充验证主体的权力。内部调度器按当前策略分别指派知识提议核验与任务验收。前者经 `knowledge.review` 晋升知识，后者经 `review.submit` 形成任务结论，两者没有相互代签权。未知规则、没有独立人选或缺证时禁止默认通过。

1. **收件。** 仅 work 或 resume 业务段的成功 finish 可产生候选。核票、快照、必需动作和产物。`result.output_refs` 各项必须属于同项目和被审 Run，文件核 run_id，知识提议核 author_run_id。不能以别人的产物、导入的输入或作者声称的动作回执充当产出。提议被验收不代表知识已晋升。dispatch 确认产生 yielded 与恢复点，待后续业务段交付。Kernel 同事务结束被审 Run、注销运行票、释放执行槽、按网关明细结算并保留费用未知项，Task 进入 verifying，写 verification_jobs。`result.usage` 只核对，不重复扣费。
2. **冻结。** 按下节固定清单，以 target_run_id 和 manifest_hash 唯一建工作，无人选时保存原因，不伪造 reviewer_id。任务执行、输入、证据版本或策略变化使旧工作失效，不能只换人沿用。
3. **回避。** 选择时和提交时都排除作者本人、祖先、后代、共同生成本次产物的人、受作者控制的身份及可改写本轮规则的人。owner 也须独立。无人选时 Task 转 blocked 并说明 NO_INDEPENDENT_REVIEWER。人选恢复后经 blocked→pending 重新校验，只有该候选 Run 已成功且当前证据仍全有效，才经受限转换 pending→verifying，沿用原候选而不重跑。
4. **指派。** 按到期时间、请求时间和稳定 ID 排序，必需工作优先。无槽时等待。每个工作至多一个 pending Review。取槽后构造 ReviewRequest，固定 review_id、reviewer_id 和当轮版本。指派到期或人选失权时撤票、释放槽、旧指派转 superseded。重新指派须有新轮次和新 ID，保留已有终态。
5. **取证。** 确定性检查器 V 以本轮 E 票调用 `GET /api/v1/worker/evidence/{id}`。获指派的人审以 owner 会话调用 `GET /api/v1/reviews/{review_id}/evidence/{id}`。两条路径都必须带 kind 和 version 查询参数，每次重验当前指派、清单、读取权、时效、实际字节及散列。E 只读。V 经内部命令服务提交，人审经 `POST /api/v1/commands` 提交，不接受客户端自报身份。

### 2.1　如何复算同一份候选清单

- `required_checks` 先取 Task.criteria 原顺序，生成 local.1 到 local.100 范围内的连续键，再取当前映射到此 Task 的全部 Mission 条目，按真实键的 ASCII 字典序排列。每项固定 key 与 text。Mission 禁用 `local.` 前缀。未映射的子任务也要检查全部本地标准。`criteria` 是这个数组逐项取 text 的结果，禁止另填或删改。
- `input_manifest_hash` 必须等于该 Run 的 [SnapshotManifest.manifest_hash](06-Knowledge.md)。从清单和交付记录取获准的真实输入、产物、必需来源与接收回执。将本轮检查需要的 Evidence 按 (kind,id,version) 去重，kind 和 id 按 ASCII、version 按数值升序排列。同键不同散列、无法取得必需来源或超过契约上限时停止并说明原因，不得截去检查项。另存各检查允许的证据及必需的证明条件。
- 仅取 ReviewRequest 中 `task_id, target_run_id, graph_revision, snapshot_id, criteria_version, policy_version, input_manifest_hash, required_checks, evidence` 九个同名字段组成对象。按 JCS 规范化，取 UTF-8 字节的 SHA-256 小写十六进制作为评审 `manifest_hash`。不含指派人、轮次、重复的 criteria 或结论。换人后能复算同一候选。证据的 sha256 对应所读取的原始字节。

## 3　判定与提交

ReviewSubmit 带 `review_id, task_id, target_run_id, snapshot_id, criteria_version, manifest_hash, verdict, checks, evidence, reason`，外层 expected_version 对比 Review.version。由服务端按指派取 graph_revision 和 input_manifest_hash，不接受提交者覆盖。评审结果经 ReviewView 展示，request.evidence 为候选材料，外层 checks 和 evidence 为本轮判断依据。

每项 `checks[{key,evidence}]` 的键须唯一、属于 required_checks，且逐项提供非空证据。pass 要求键集合完全相等，各项分别满足对应规则。fail 至少给出一个失败键、可复核的反证和差异说明。无法裁决时 abstain 可无证据，理由必填。顶层 evidence 恰为各项证据去重并集。相同文件可用于多项，须分别验证相关性，不能仅凭引用数量推定覆盖。证据须匹配候选清单中的种类、ID、版本和散列，或是本轮可信派生报告。

规则检查器在受控存储登记不可变 check_report，固定 review_id、检查键、规则修订、候选散列、观察值和预期。登记前重验指派和目标。同键同规则仅一份，核对原始字节后可供本轮该键引用。派生报告不反写候选清单。人审不能豁免强制规则。禁止用另一轮报告、未落盘的自测摘要或作者自报的“测试全部通过”替代。

```text
evaluate(request):
    manifest = load_authorized_manifest(request)
    if missing_rights_or_inputs(manifest): return abstain(reason)
    checks = run_required_rules(manifest, request.required_checks)
    if any_proven_mismatch(checks): return fail(evidence, reason)
    if not every_required_check_decidable(checks): return abstain(reason)
    return pass(evidence_for_every_key(checks), reason)

commit_review(submission):
    with kernel_command_in_global_lock_order:
        assert_current_assignment_and_independence()
        assert_review_pending_and_expected_version()
        assert_identical_subject_and_frozen_manifest()
        assert_current_graph_criteria_policy_and_input_bindings()
        assert_check_coverage_frozen_refs_or_bound_reports()
        if pass:
            require full_required_coverage and no_blocking_effect
            commit_verdict_task_success_and_progress_in_one_transaction()
        else:
            apply_bounded_failure_or_abstention_policy()
        append_events_and_delivery_records()
```

文件解码、规则执行、散列计算和人审都在事务外完成。按 [Kernel 锁序](08-Kernel.md) 先核身份和同键回执，再锁控制与容量、范围和授权、项目图与知识、Task 和 Run、工作与指派、账本及动作，事件水位最后取。核对固定内容标识、当前版本、有效时刻、授权代次和前驱证明。被审 Run 已终结，不再要求作者持有运行票。非指派主体或自审返回 403，对隐藏对象返回 404。有效主体提交旧版本或失效清单返回 409，形状合法但证据不匹配返回 422 EVIDENCE_MISMATCH。拒绝不顺带更新指派或缴销证据。

| 分支 | 必须保留 | 处理 |
|---|---|---|
| pass | 被审清单、规则版本、每个条目的证据和独立主体 | 同时提交任务成功、当前成果引用和进度。唤醒后继须再次查当前依赖 |
| fail | 可复核的差异、输入和失败条目 | 安全可重做且轮次未尽时回 ready，消耗新执行轮。耗尽则 failed。若有未决效果先 blocked |
| abstain | 所缺事实、权限、歧义或检查失败原因 | 不算成功或已知错误。转独立人审或 blocked，不能无限调用检查器 |
| superseded | 失效依据和替代指派 | 原结论不能提交。旧证据供审计，重建当前输入或指派 |
| 同键重传或版本竞争 | 脱敏回执与唯一结论 | 重新鉴权后同键同体只读回执，另一键在本轮已终结时 409 |

### 3.1　旧成果在新图内何时有效

首个 PASS 对每个实际映射的 Mission 键写 acceptance_proofs，关联 review_id 和精确证据，source_proof_id 为空。无映射前驱仅凭本地检查和独立 PASS 满足依赖，不能增加 Mission 的分子。标准升版、输入撤权、证据失效都不能对原记录补签。

改图前按拓扑顺序逐个复核保留的 succeeded 节点。必须是同项目同任务，前一修订中证明仍有效，标准版本、检查键及文字、策略、输入绑定、权限、证据版本及散列不变，直接前驱集合完全相同且每个前驱均已在新图重新证明。只有图修订号与出边等不影响验收的变化可以沿用。保留原快照和原评审，按新图复验其全部材料，不能把旧快照发给新 Run。

对通过复核的节点，在 graph_nodes 记录 source_revision、review_id、equivalence_hash。散列覆盖源与目标图修订、任务 ID、原候选散列和按 ID 排序的前驱证明依据，采用相同 JCS 散列规则。有映射的另逐键建本图 acceptance_proofs，source_proof_id 指向前一有效证明。委派 U→P→B 改成 U→C→P′→B 时 U 可以据此沿用，C 仍须独立验收。缺证明时拒绝该次沿用，改建后继。不会新增一次 PASS、改写历史或刷新执行次数。

后续撤销沿输入、前驱和证明引用传递。读进度、准入、提交验收及父任务恢复均重验完整来源链和即时授权。源证明失效则所有依赖它的当前资格立即失效，即使异步索引尚未更新。新图关联只证明已通过结果的等价性，不能让旧图迟到的 finish 或评审直接进入新图。

## 4　评审竞争与故障

- **输入改版先提交。** 评审者读取本项目接受头 v1 后，知识接受了 v2。接受事务记录旧快照失效、撤下待审资格和读票，旧 PASS 的新请求只返回冲突。到期无写入者时先按当前时钟拒绝，由监督器另行补记。即使 SSE 延迟，查询也不能继续计入旧成果。
- **评审先提交。** 记录 v1 在当时通过，随后本项目接受头改为 v2 使当前资格失效，进度回退。两个提交各有游标，历史 PASS 的时间与依据不改变。跨项目绑定的固定分享按原 share_id 和用途重验，不因来源项目另有新头就切版。
- **评审者中断。** 检查运行有单独的占用与截止时刻。到期释放验证槽，不重复计费。持有者失效后不得提交，另一指派按新版本接手。中断不能误报为成果不合格。
- **判定后响应丢失。** 通过原命令键取回回执，后继任务由依赖事实与唯一唤醒记录保护。事件重复投递不产生第二次通过或第二次派发。

## 5　复现示例、反馈和证据导出

对 [T15 输入](../../examples/m1-reproduction/v1.csv)，规则检查器独立读取四个整数 2、4、6、8。若 A 给出 n=4、sum=20、mean=6.0，实际均值为 5.0，返回 fail 并指出均值与原始列不符。若给出 v2 的正确均值却附 v1 来源，同样不得通过。B 的验收需要正文、A 的同版散列、独立 PASS 及输入清单。不能只比较字符串中的一个数字。

已提交的失败按确定性差异、证据缺失、版本失效、拒绝授权、运行故障和主动弃权分别统计。外部隐藏标准仅供评估，不进入执行请求。误通过须有独立真值，未知项单列。M1 导出验证时间、指派类型、证据散列、版本和费用可知性，禁止携带凭证及私有正文。候选策略不得降低最低检查要求或自行晋升生产策略。

| 节点 | 签收依据 |
|---|---|
| M1-08a、M1-10a | T06/T07 的版本竞争及 T15 基础流程，作者无权自评，未评审不计成功 |
| M1-08b、M1-10b | T12 全部回避和同版判据，T11 父后继唯一唤醒，T13 复核不能绕过暂停与上限 |
| M2-04、R-01 | T19 原始证据可还原，T23 必需与可选复核分列、按项目组配对，负结果完整保留 |
