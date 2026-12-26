# 06　Knowledge　知识、文件与可追溯输入

科研复现需要回答“这个数来自哪个输入，当前结论还能不能用”。本域保存知识版本及来源，按授权为每次执行固定输入清单，向工作台提供当前可用性。只有 Kernel 能提交记录、提升版本和改变交付资格。搜索索引、黑板、缓存和会话内容都不能代替库内版本。

## 1　模块和边界

| 模块 | 输入 | 输出和限制 |
|---|---|---|
| 文件存储 | owner 的 ArtifactImport 或当前 Run 的 ArtifactUpload | 原子保存字节并提供 ArtifactRef，文件存在不自动构成验收证据 |
| 版本服务 | knowledge.propose、knowledge.review、knowledge.share | 生成不可变版本、接受头、分享关系及需重验的项目集合 |
| 可见性检查 | 主体、祖先授权、项目、来源和版本 | 可读引用与脱敏拒绝原因。检索前和取正文前分别检查 |
| 上下文构建 | 候选任务、图、标准、spec、策略、可用输入和预算 | SnapshotManifest 和有界 ContextBundle。执行时不得隐式切换到最新资料 |
| 失效分析 | 接受头变化、引用撤回、文件问题、标准与图修订 | 受影响快照和原因。Kernel 据此阻断旧结果提交 |
| 黑板 | 同一读视图的目标、阻塞、知识、成果和决策 | 只读引用投影。无写入口，丢失可重建 |

## 2　来源、授权与版本

每条记录有来源项目。agent_private 和 session 由有效运行票推导所属 Agent 及当前会话，缺少绑定时拒绝新建。project 在项目内按授权共享，global 需 owner 明确同意。私有与会话记录只在所属授权范围内进入上下文，不能通过修改 visibility、引用、消息或派生身份变成共享输入。会话过期时保留必要的审计标识，后续正文读取和依赖资格失效。owner 的管理权本身不构成读取私有资料的许可。

1. **收件。** owner 经 `POST /api/v1/artifact/import` 提交来源、项目、类型和字节。取回 ArtifactRef 后只用 `{kind:"artifact",id,version}` 写入 provenance。禁止把包含 mime、size、sha256 的完整响应直接塞进引用。来源非空，逐项核版本、项目和可见性。用户文本只作数据。
2. **提议。** `knowledge.propose` 首次 item_id、expected_version 为空，base_revision=0。更新不改变所有者和范围。R 用 `GET /api/v1/worker/targets/knowledge_item/{id}` 取当前 version 与 accepted_revision，对应外层 expected_version 和载荷 base_revision。锁条目重验两值，增加提议序号与条目版本，保留基线、作者和服务端推导的 author_run_id，owner 提议时该运行 ID 为空。同基线同版本并发只能一个成功，另一请求 409。提议与拒绝均不更新接受头。
3. **晋升。** `knowledge.review` 指定 version_id、verdict 和 reason，外层版本对准所属 Item。owner 为提议者时须由内部独立主体 V 验证。owner 提议 global 代表明确同意该版本公开到全局授权范围，V 仍独立验版。R 提议 global 只能由有权且独立的 owner 审查接受。不能把私有来源自动公开。无合规审查人时保留 proposed。锁内核提议归属、状态、所基于的已接受修订、审查资格和来源。接受时改变 head_accepted_id，递增项目 knowledge_epoch 并通知失效。拒绝不复用提议序号。已抢先晋升的其他提议使旧基线提交返回 409。
4. **分享与撤销。** owner 用 `knowledge.share` 提交固定 version_id、目标项目、用途、期限及 share 或 revoke。仅 project 范围内已接受且可分享的版本可定向授权。按版本与目标锁唯一关系，撤回按当前 Item.version 且用途、期限与记录匹配，不能撤掉另一笔授权。分享变更提升条目版本、相关授权代次和目标项目知识代次。原文与版本 ID 均不变。过期依据数据库时钟即时判定，不能等清理程序。重新授予新建 share_id，旧快照不能复活。

**四个数字不可混用。** Item.version 约束提议、审查与分享命令，revision 是知识提议序号，accepted_revision 为接受头的提议序号，可以跳号。指向内容的 MaterialRef.version 则取不可变知识版本资源自身的 version。举例，提议 1 被拒绝，提议 2 被接受，下一提议基线是 2。若该知识版本资源自身为 1，引用仍填 1。当前版本视图提供 author_run_id、sha256 和授权可见的 shares。分享状态单独查当前授权，不能因原文版本未改就沿用缓存。

全局记录变化增加 global_epoch。M1 保守重验使用全局资料或检索覆盖不全的项目。即使后台扫描未完成，读取、派发、finish、评审和完成度查询也必须比较权威代次。扫描时间差不能成为接受旧版的窗口。

### 2.1　逐个锁定输入来源

| bindings.kind | 入选条件 | 继续执行或验收时必须成立 |
|---|---|---|
| head | 固定本地或 global 的已接受版本。私有和会话输入还须属于当前身份及有效会话。share_id 为空 | 条目当前接受头仍是该 version_id，资格、授权代次、内容散列匹配 |
| shared | 跨项目只引用有权使用的已分享版本，绑定实际 share_id，校验目标和用途 | 同一有效分享仍在期内。源项目接受 v2 不切换目标固定的 v1，也不因此改变目标的分享绑定。若 v1 本身撤回、不可读或内容失效，立即停止使用 |
| artifact | 固定 owner 导入文件、已独立通过的前驱产物或受控恢复点限定的本轮中间文件，share_id 为空 | 对象与文件均在、内容相符、范围可读。依赖产物须有当前图证明，中间文件须有匹配的恢复记录，不能替换为同名文件 |

授权仅覆盖本次版本正文及获准的元数据。分享不转授，不隐含任何来源附件或未来版本的权限。目标若必需原始文件，须另有合法读取依据，否则阻塞，不能顺着 provenance 穿透。对已共享的同一版本撤回后再分享，哪怕新旧用途相同，目标仍需重新构建快照。目标主动改用 v2 必须先获 v2 授权，再显式更新任务输入。

## 3　上下文构建和失效判定

```text
prepare_input(task, binding, policy):
    head = read_consistent_heads(task, binding, policy)
    required = criterion_inputs + dependency_outputs + explicit_version_refs
    if any missing_or_denied(required): return blocked(INPUT_UNAVAILABLE)
    selected = authorized_versions(required)
    remaining = token_limit - fixed_instructions - cost(selected)
    if remaining < 0: return blocked(CONTEXT_LIMIT)
    hits = retrieve_in_authorized_scope(head, query)
    append_in_stable_order(selected, hits, up_to=remaining)
    coverage = classify_query_and_truncation(hits, selected)
    return manifest(head, selected, coverage, token_limit)

admit_or_commit(candidate):
    lock_relevant_heads_in_kernel_order()
    require current_grants_allow_every_ref(candidate)
    require same_versions_and_readable_content(candidate)
    if mismatch: reject SNAPSHOT_STALE
    freeze_or_consume_exact_manifest(candidate)
```

- 必需材料不可被可选检索挤出。任一前驱需要的产物缺失即阻塞。可选记录按已配置相关度、修订时间和稳定 ID 排序。无可靠的 token 估算且受严格上限约束时拒绝该候选。未知、截断与完整覆盖三种情况分别标为 unknown、partial、complete。保留查询摘要、过滤范围、命中 ID、未纳入原因、计量方式与代次，不在通用事件中保存敏感查询。
- 从 Task 的 `required_inputs`、已通过前驱的确切输出和规则要求的来源组成必需集合。去重后按 `(kind,id,version)` 固定渲染顺序。`SnapshotManifest.refs`、`input_evidence`、`bindings[].ref` 逐项一一对应，禁止缺项、重复和同一引用两种绑定。bindings.auth_epoch 来自该项实际授权范围，另存执行主体授权依据。每项只允许 artifact 或 knowledge_version。必需集合超过契约上限时阻塞并要求拆分，不能静默截断。可选项裁剪后覆盖标为 partial。
- 文件 SHA-256 按原始字节计算。知识正文按原字符串的 UTF-8 字节计算，不修剪、换行替换或做 Unicode 归一化。使用 64 位小写十六进制。输入散列取 SnapshotManifest 去掉 `manifest_hash` 和 `stale` 后的固定字段，按上述顺序排列三个数组，按[接口规范](../04-Interfaces.md)的 JCS 编码、UTF-8 与 SHA-256 计算。失效显示字段不能参与散列。评审的 input_manifest_hash 引用此值，评审自己的 manifest_hash 另算。
- work 或 resume 通过 `GET /api/v1/worker/context/{id}` 读取当前票对应的 snapshot_id。ContextBundle.refs 和 input_evidence 与该清单逐项一致，`ContextBundle.input_manifest_hash` 和 `RunLease.binding.input_manifest_hash` 均取该清单散列，允许动作按最新授权收窄。取字节用 `GET /api/v1/worker/evidence/{id}`，查询参数为 kind 和 version，再核凭证、授权与实际散列。消息仅作通知，新材料变为必需输入时先修订并重建执行上下文。
- resume 重建清单时，`RunLease.binding.checkpoint_refs` 仅包含与本次恢复点对应、原执行获准且当前仍可读取的材料。它们是新清单的子集，不能以中间文件冒充前驱已验收的成果。动作结论由 RunLease.actions 和 ContextBundle.actions 另行绑定。接收回执只作动作或评审证据，不进入 refs、input_evidence 或 checkpoint_refs。dispatch 无业务正文与检查点材料读取权。
- 快照事实不可变。stale 来自独立的失效记录与当前版本比较。项目知识变化时 M1 先撤下相关当前成果，覆盖不完整按整项目处理。旧执行的写资格失效，已产生的费用和动作回执仍要入账。派发后再发生的撤权无法收回已经出域的材料，应记录影响并停止继续发送。M3 只有在依赖完整性有证据时才允许缩小重验范围。
- **两种快照。** snapshot_id 是 Run 输入。view_id 是 UI 分页读视图，具有短期有效性。分页视图被丢弃不影响原始证据，不能把新页面的引用替换到已有 Run 清单。

**失效与提交竞争。** 在锁外解析受影响的范围和引用集合，在 Kernel 规定的顺序内锁定控制、范围与身份、涉及的源和目标项目、图、知识及授权依据，再处理 Task、Run、验证工作和评审。锁内出现此前未知的受影响范围时回滚重算。知识接受、分享撤回或文件隔离在同一次提交改变权威资格，写失效原因与事件。待审指派失效，旧 PASS 仅保留历史。过期先按当前时钟拒绝，由监督器补记失效。刷新前端、恢复授权、重启或重新派发都不撤销原失效记录。进度、下游准入和评审共用同一资格判断，禁止仅按缓存的 stale 布尔值放行。

## 4　文件一致性、清理和恢复

M1 严格解码非空 base64 后限定 1 MiB，检查实际字节、允许的 MIME 和文件类型。由服务生成相对路径，写专用临时目录，计算 SHA-256 和大小，确保持久化后同一文件系统原子移入内容寻址目录。并发同散列写入须核对既有字节。物理去重不共享逻辑权限，禁止根据是否命中散列向请求者披露他人文件。

保存逻辑引用前重新核权限、租约和内容。先放文件后提交 DB。为未提交文件保留短时写入保护，按散列串行化建引用与清理。崩溃遗留文件超过宽限期后，二次确认无引用、活跃写入、备份固定或保留义务，方能清理。丢失、散列不符或被删的已引用文件须隔离并产生失效记录，保留 tombstone 和原散列，不能静默换用同名文件。恢复流程见[部署与恢复](../08-Deployment.md)。

## 5　验收示例

在 [T15](../06-Acceptance.md) 中，owner 导入 v1.csv，提议正文按该 CSV 原样解码，来源指向导入文件。独立检查器核行数、表头、内容对应和散列后晋升。A 固定已接受版本，规则要求的原文件也须在清单内。B 只使用已验收 A 的实际产物及相应来源证明。v2 必须更新同一个 Item，只有 proposed 时不改变旧图进度。v2 获接受后，v1 结果退出当前聚合，迟到的同版授权旧提交返回 409。不能因为两次报告文本碰巧相同就沿用旧证据。

| 节点 | 可观察的通过条件 |
|---|---|
| M1-03 / M1-08a · T06 | 同基线并发仅一个新提议，审查人不能自证。已授权跨项目只读特定版本，撤销后旧游标和旧引用失效 |
| M1-06a / M1-08a · T07、T12 | 清单构造后、准入前改版导致重新选择。核验前撤销引用不得提交 PASS，历史证据保留 |
| M1-09b / M1-10b · T14、T15 | 黑板和 Inspector 的当前版本、覆盖程度、阻塞理由一致，导出无正文和凭据 |
| M2-04 · T19 | 备份清单与 DB 逐项匹配，破坏任一字节后不自动恢复运行 |
