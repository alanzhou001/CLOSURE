# CLOSURE 工作台

本地 React 与 TypeScript 客户端使用 React Flow 绘制任务和团队关系图。契约测试在 Node 进程内执行，固定样本不参与生产包构建。

## 安装与校验

在 `web` 目录中使用 Node.js 22.12 或更高版本。首次安装从锁文件取包，不需要模型凭据。

```sh
npm ci --ignore-scripts --no-audit --no-fund
npm test
npm run build
```

已有本机对应平台的 npm 缓存时，可在 `npm ci` 中加 `--offline`。生产文件写入 `dist/`，随构建附带 `THIRD_PARTY_NOTICES.md`。依赖版本、分发包校验值和许可证类型见 `package-lock.json`。Vite 开发入口只监听回环地址。

## 契约同步

[领域定义](../contracts/domain.schema.json)与 [OpenAPI](../contracts/openapi.json) 是结构和传输规则的来源。`npm run generate` 重建 `src/contract.generated.ts`，类型和摘要随契约一起提交。`npm run check:generated` 校验漂移。

- TypeScript 负责结构、接口名称、命令和读模型的联合类型。测试在内存中逐字面量编译正例和交接记录。
- Ajv 按 2020-12 草案及完整格式规则检查 268 个样例，负例比对 JSON Pointer 与失败规则。同时检查旧版探针、交接记录、状态轨迹及跨记录的证据关联。
- 类型、格式和样例通过不代表真实事务、权限、迁移或界面已通过验收。业务操作由服务端再次核验。
