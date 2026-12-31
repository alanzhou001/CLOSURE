# CLOSURE

[![验收](https://github.com/alanzhou001/CLOSURE/actions/workflows/test.yml/badge.svg)](https://github.com/alanzhou001/CLOSURE/actions/workflows/test.yml) · [MIT](LICENSE) · [M0 / M1 验收记录](IMPLEMENTATION_STATUS.md)

CLOSURE 是一个本地任务工作台。可以给研究目标设定验收标准，把任务连成依赖图，分配执行身份和调用预算，再由独立检查器核验产物。输入换版会撤下过时的成果，历史记录仍可回查。

**多个项目共用团队。** 从首页查看「全局协作」，在「运行」核对共享队列、待办与用量。科研和工程争用一位专家时，系统会先找到满足权限、预算和独立核验要求的安排，再在有限时间内比较其他次序。你可以保留原计划、批准新时序，或在建项时授权成员自行创建一个临时子 Agent。跨项目证据和技能按版本单独授权。[M6 使用指南](docs/M6-Guide.md) · [运筹模型](docs/M6-Model.md) · [可复现实验](docs/M6-Experiments.md) · [可行解与计算量](docs/M6-Feasibility.md) · [验收与上线状态](docs/M6-Results.md)

**批准分工后自动协作，成果由你验收。** 在委托中选择「AI 团队执行」。CEO 根据目标和所选材料拟案，调度器按依赖、身份、主备连接、工具、期限与额度排程。你可修改人选或任务，批准后自动组队、领取、交接与独立核验。回到原对话查看报告，可以只退回一项、停止执行或单独确认验收。新能力默认关闭。[使用步骤与适用范围](docs/M5-Team.md) · [调度模型、算法与对照](docs/M5-Scheduling.md) · [团队执行验收记录](docs/M5-Results.md)

**在总协调者（CEO）私聊中建项目，或给已有项目追加任务。** 从首页打开「与总协调者对话」，写下需求后选「新建项目」或「追加任务」。你可以在原窗口补充口径、修改和复核方案。明确批准当前版本后，系统创建项目与任务，或只向所选项目追加获批任务。回执和本批验收进度留在原会话。详见[私聊操作指南](docs/M4-Planning.md)。

 即使没有 API 密钥，也能从首页新建委托，手工安排任务并运行本地计算。还可以在设置中管理模型、费用与调用上限，给每位 Agent 选择主备连接，请总协调者、空间负责人或指定成员澄清目标和拟案。批准方案与验收成果分开进行。

构建后执行 `scripts/m4 start`，在另一终端运行 `scripts/m4 issue`，到[本机端口 8644](http://127.0.0.1:8644)配对。首次使用默认关闭模型调用。详见[模型设置与对话](docs/M4-Workbench.md)、[新建委托和验收步骤](docs/M4-Planning.md)、[升级与回退](docs/M4-Upgrade.md)、[阶段清单](contracts/m4-tasks.json)和[1.2.0 的历史验收记录](docs/M4-Results.md)。

默认启动 M1 模拟环境，使用确定性执行器和独立的本地接收器，无需模型密钥。可在独立验收库按 [M2 接入手册](docs/M2.md) 启用双提供商、隔离 CLI 和只读 MCP。真实外部写入保持关闭。通过 [M3 启动与验收手册](docs/M3.md) 在独立实例使用定时任务、影子简报和策略回放。实测范围及限制见 [T16–T19 实测记录](docs/M2-Results.md) 和 [T21 目标 Mac 验收记录](docs/M3-Results.md)。

![科研复现工作台，两个标准均通过，项目额度已使用五次](docs/results/workbench.png)

## 本地启动

开发环境使用 Python 3.13、uv、Node.js 24、npm 和 PostgreSQL 16。使用 macOS 或 Linux 普通用户运行。请将 PostgreSQL 服务端的 `initdb`、`pg_ctl`、`postgres` 加入 PATH，或设置 `CLOSURE_PG_BINDIR` 为它们所在的目录。

```sh
git clone https://github.com/alanzhou001/CLOSURE.git
cd CLOSURE
make bootstrap
make local
```

打开 [本地工作台](http://127.0.0.1:8640)。另开终端进入同一仓库，执行 `scripts/closure issue`，将生成的一次性配对码填入网页。配对码五分钟内有效，不要把它写进脚本或提交到仓库。

`make local` 使用仓库下的私有目录 `.local/`，自动启动独立 PostgreSQL、迁移、API 与模拟调度器。数据库只监听私有 Unix 套接字。按 Ctrl+C 同步停止服务和本次启动的数据库，数据保留。下次从同一目录运行即可继续。请保留系统暂停状态直到核对完成。

## 五分钟示例

首次使用可以在空库执行以下命令。CLI 用独立配对码取得会话。此示例将创建一个新项目，导入 [v1.csv](examples/m1-reproduction/v1.csv)，执行计算与报告两项任务。

```sh
scripts/closure issue | scripts/closure pair
make demo
scripts/closure status
scripts/closure inspect tasks
```

在首页查看两个已验收标准。打开「运行」里的报告任务，可读到 `n=4, mean=5.0`。正常示例共结算 2 次模拟调用。上图来自带故障和换版的完整验收，合计 5 次。

也可以从空库在首页选择「科研复现」，登记后在「设置」找到执行器 ID。先独立配对 CLI，再用 `scripts/closure attach <worker-id>` 在本机完成引导。网页示例与 `make demo` 都会创建初始能力和账户，请在各自的空库操作。

| 操作 | 命令 |
|---|---|
| 暂停或恢复 | `scripts/closure pause`、`scripts/closure resume` |
| 查看审批与逐项核对 | `scripts/closure approvals`、`scripts/closure reconcile list` |
| 导入文件 | `scripts/closure artifact import <project-id> <file.csv>` |
| 提议知识 | `scripts/closure knowledge propose <project-id> <file.csv> <artifact-id> [--item <id>]` |
| 先预览再提交完整命令 JSON | `scripts/closure graph preview <file>`、`scripts/closure graph commit <file>` |
| 查看已生成文件 | `scripts/closure content <artifact-id>` |
| 导出脱敏记录 | `scripts/closure export <new-directory> <project-id> ...` |
| 生成本地检查点 | `scripts/closure backup <new-directory>` |

## 复现验收

准备一个可创建隔离 schema 的专用 PostgreSQL 测试库。设置 `CLOSURE_TEST_URL`，形式见 [.env.example](.env.example)。完整验收还要求本机有 Chrome 和 PostgreSQL 服务端二进制，可执行 PG 真重启。请在干净的 Git 工作树运行。

```sh
(cd web && ./node_modules/.bin/playwright install ffmpeg)
make test
make acceptance
```

普通回归覆盖契约、迁移、领域和 HTTP。完整验收增加真实浏览器、多实例重启、M2 至 M6 离线测试与 T42 至 T48 专项记录，含五档宽度录屏和双项目全程录像。T46 的连续 24 小时零调用需要单独实测。真实提供商、实机宿主、联网材料和费用需要另行授权。离线证据路径为 `evidence/<commit>/<case>/<run>/`，任何跳过的必测项都会阻止签收。两遍独立验收需要分别运行两次。若有现成开发数据库，可设置 `CLOSURE_URL` 后用 `make dev` 手动控制调度，再从已配对 CLI 执行 `scripts/closure tick --until-idle`。

每次完整验收都会打印十位运行号。将同一提交两次运行的证据放在同一个 `evidence/` 下，运行 `.venv/bin/python scripts/compare.py <第一次运行号> <第二次运行号>`。脚本检查每组记录是否齐全，核对两遍的产物散列、回执水位、预算、重启状态和导出行数。运行号相同、缺少必测组或结果不一致时返回非零退出码。

## 工程资料

[任务计划](docs/05-Implementation-Plan.md) · [验收剧本](docs/06-Acceptance.md) · [接口](docs/04-Interfaces.md) · [实现决策与限制](docs/ADR.md) · [依赖说明](docs/Dependencies.md) · [前端测试](web/README.md)

| 子系统 | 主要实现 |
|---|---|
| [Goal](docs/subsystems/01-Goal.md) | [目标、任务图和验收聚合](backend/closure/goals.py) |
| [Cognition](docs/subsystems/02-Cognition.md) | [计划快照与有界轮次](backend/closure/planning.py) |
| [Decision](docs/subsystems/03-Decision.md) | [筛选、排序和准入](backend/closure/decision.py) |
| [Composition](docs/subsystems/04-Composition.md) | [长期身份和参与关系](backend/closure/identities.py)、[身份、组织和授权](backend/closure/organization.py) |
| [Execution](docs/subsystems/05-Execution.md) | [租约](backend/closure/execution.py)、[动作审批](backend/closure/effects.py)、[计量](backend/closure/budget.py)、[会话调用](backend/closure/dialogue.py) |
| [Knowledge](docs/subsystems/06-Knowledge.md) | [受控文件、版本和快照](backend/closure/knowledge.py)、[线程上下文](backend/closure/conversations.py) |
| [Verification](docs/subsystems/07-Verification.md) | [独立验证及证据清单](backend/closure/verification.py) |
| [Kernel](docs/subsystems/08-Kernel.md) | [事务和身份边界](backend/closure/kernel.py)、[HTTP](backend/closure/api.py)、[持久化](backend/closure/store.py) |
