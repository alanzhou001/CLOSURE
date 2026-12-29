# CLOSURE 工作台

本地 React 与 TypeScript 客户端使用 React Flow 绘制任务和团队关系图。契约测试在 Node 进程内执行，固定样本不参与生产包构建。

后续界面开发沿用 UI v1.0「深空画布」。参见[设计与适配原则](AGENTS.md)、[视觉参数](design/design-tokens.json)和[标识](design/closure-mark.svg)。各阶段共用深色主题。在 [M3 模式](../docs/M3.md) 下，首页展示所有可见项目，运行页提供计划与草稿状态，设置页支持当前会话配色。

在 [M4 工作台](../docs/M4-Workbench.md) 中，首页按当前用户可见范围展示全局协作关系和运行监控。项目选择器继续控制项目详情。空库可以创建身份、开始对话或直接[编排委托](../docs/M4-Planning.md)。设置页管理主备连接和上限，密钥只通过运行服务的 Mac 本地提示框输入。浏览器通过闭合契约读取引用。写入与预览的校验器首次操作时加载。

[M6 跨项目工作台](../docs/M6-Guide.md) 沿用六个入口。首页看跨项目执行与阻塞，运行页切换待办、时段和调度记录，项目详情核对交接，知识页管理版本、共享、检索和复算技能。方案内可单独允许一次临时子 Agent。配对失效时清空本地视图。

## 安装与校验

在 `web` 目录中使用 Node.js 22.12 或更高版本。首次安装从锁文件取包，不需要模型凭据。

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm test
npm run build
```

完整验收另需 Chrome 和 Playwright 的录屏程序。在此目录执行 `./node_modules/.bin/playwright install ffmpeg`，再从仓库根目录运行 `make acceptance`。使用自定义浏览器目录时，安装和验收须传入相同的 `PLAYWRIGHT_BROWSERS_PATH`。

已有本机对应平台的 npm 缓存时，可在 `npm ci` 中加 `--offline`。生产文件写入 `dist/`，随构建附带 `THIRD_PARTY_NOTICES.md`。依赖版本、分发包校验值和许可证类型见 `package-lock.json`。Vite 开发入口只监听回环地址。

## 契约同步

[领域定义](../contracts/domain.schema.json)与 [OpenAPI](../contracts/openapi.json) 是结构和传输规则的来源。`npm run generate` 重建 `src/contract.generated.ts`，类型和摘要随契约一起提交。`npm run check:generated` 校验漂移。

- TypeScript 负责结构、接口名称、命令和读模型的联合类型。测试在内存中逐字面量编译正例和交接记录。
- Ajv 按 2020-12 草案及完整格式规则核验当前契约的全部正负样例，负例比对 JSON Pointer 与失败规则。同时检查旧版探针、交接记录、状态轨迹及跨记录的证据关联。
- 类型、格式和样例通过不代表真实事务、权限、迁移或界面已通过验收。业务操作由服务端再次核验。

## 使用本地工作台

由本地 CLOSURE 服务在同一回环地址提供 `dist` 与 `/api/v1`。完成根目录的 Python 环境及 PostgreSQL 配置后，在根目录启动 `python -m closure serve`。默认地址是 `http://127.0.0.1:8640`。各终端使用相同的本地实例环境。

1. 在另一终端运行 `python -m closure issue`，把一次性配对码交给浏览器。网页清空输入框，只使用服务端签发的会话 Cookie，防伪令牌放在内存中。不要分享配对码或将其写入文件。
2. 在首页选择“配置科研复现”。逐项登记模拟能力、空间、目标、项目、智能体、授权、预算和执行器。各步骤单独生效，若中断，请先核对已建记录。
3. 为命令行另行配对，按首页提示引导该执行器。用“知识”导入 `examples/m1-reproduction/v1.csv` 并提议。执行 `python -m closure tick --until-idle` 等待独立核验。
4. 在“空间”编辑任务图，填入 A → B 草稿，预览后提交。再次执行调度命令。在“运行”查看评审和产物。修订知识并接受第二版后，核对失效结果、后继输入和验收映射，再次预览提交。
5. 首页与侧栏展示控制状态。全局暂停后需要显式恢复。网络中断时会显示陈旧提示，按已应用的游标补读。失效游标会触发完整重建。不要通过重复提交来猜测写入结果。

## 浏览器集成测试

用根目录虚拟环境，预先构建工作台。需要本机 Chrome 或 Playwright 对应版本的 Chromium。可设置 `CLOSURE_CHROME_CHANNEL=chrome` 指定通道。浏览器测试不会请求外部模型服务。

在 `web` 目录中，将 `CLOSURE_TEST_URL` 指向允许创建临时 schema 的测试 PostgreSQL 库，执行以下命令。每个用例文件使用独立的临时 schema、本地目录与端口，运行结束后清理。可选的 `CLOSURE_EVIDENCE` 必须是绝对目录，保存模拟测试截图和 JSON 摘要。

```sh
../.venv/bin/python scripts/e2e.py --grep T14
../.venv/bin/python scripts/e2e.py models.spec.ts dialogue.spec.ts intakes.spec.ts planning.spec.ts apply.spec.ts delegation.spec.ts
```

- 模型设置与规划使用隔离的本地模拟传输。`models.spec.ts` 验证两家服务、三种模型、两层上限和身份分配。`planning.spec.ts` 核对三个拟案入口、退回、差异和本轮备用连接。`dialogue.spec.ts` 检查断线、私聊和委托衔接。
- `intakes.spec.ts` 和 `apply.spec.ts` 验证无凭据编排、丢回执、建项和本地执行。`delegation.spec.ts` 从设置和私聊走到成果验证，核对私聊中未选的内容不进入拟案请求。真实提供商使用[单独授权的驱动器](../docs/M4-Planning.md)。

- `workspace.spec.ts` 驱动真实工作台和 CLI，覆盖六区、键盘、任务图与团队图、拒环、权限拒绝、跨标签页冲突、两版知识和报告核对。此支线使用两次正确计算与两次报告，共四次模拟调用。含错误重做、五次结算的 T15 主线由根目录集成测试覆盖。
- `transport.spec.ts` 读入 1001 项，验证分批读取期间的并发修改、撤权、离线和重建。故障注入仅在浏览器测试中构造跳号与重复事件，超前游标由实际服务返回 HTTP 410。
- `identity.spec.ts` 创建模拟模型、智能体和授权，核对单次模型覆盖、历史规格、生命周期和带版本引用的消息。分别丢弃直接及频道消息的首个响应，重发后核对记录数和游标。
- `revision.spec.ts` 新建目标和两个项目，检查知识来源、定向分享、撤销与到期。修订验收标准后核对当前进度、旧任务和历史评审。浏览器时钟用于验证页面的到期处理，服务端有效期另由事务测试覆盖。
- `approvals.spec.ts` 在隔离环境中用受控命令准备两个模拟动作，通过页面核对、批准、撤销和处理丢失的回执。核实错误摘要被拒绝，核清动作后未知费用仍需单独结算。
- 检查已有本地服务时，可设置 `CLOSURE_ORIGIN` 和临时环境变量 `CLOSURE_PAIRING_TOKEN`，执行 `npm run e2e -- --grep Read-only`。此入口只配对并浏览六区，不能替代隔离验收。
