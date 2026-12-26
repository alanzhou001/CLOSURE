# 依赖与许可证清单

项目源码采用 [MIT](../LICENSE)。Python 直接依赖与开发依赖见 [pyproject.toml](../pyproject.toml)，解析版本和分发文件散列见 [uv.lock](../uv.lock)。下表取自在 macOS arm64 上用锁文件建立的验收环境。不同系统的条件依赖以锁文件为准。

| Python 包 | 版本 | 安装包声明 |
|---|---|---|
| alembic | 1.20.1 | MIT |
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| attrs | 26.1.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| fastapi | 0.168.5 | MIT |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| idna | 3.22 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| jsonschema | 4.26.0 | MIT |
| jsonschema-path | 0.5.0 | Apache-2.0 |
| jsonschema-specifications | 2025.9.1 | MIT |
| lazy-object-proxy | 1.13.1 | BSD-2-Clause |
| Mako | 1.4.3 | MIT |
| MarkupSafe | 3.0.4 | BSD-3-Clause |
| openapi-schema-validator | 0.9.0 | BSD-3-Clause |
| openapi-spec-validator | 0.9.0 | Apache-2.0 |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pathable | 0.6.0 | Apache-2.0 |
| pluggy | 1.7.0 | MIT |
| psycopg | 3.3.11 | LGPL-3.0-only |
| psycopg-binary | 3.3.11 | LGPL-3.0-only |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| Pygments | 2.21.1 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| python-dotenv | 1.2.5 | BSD-3-Clause |
| PyYAML | 6.0.5 | MIT |
| referencing | 0.37.0 | MIT |
| rfc3339-validator | 0.1.4 | MIT license |
| rfc8785 | 0.1.4 | Apache-2.0 |
| rpds-py | 2026.12.2 | MIT |
| ruff | 0.17.8 | MIT |
| six | 1.17.0 | MIT |
| SQLAlchemy | 2.0.59 | MIT |
| starlette | 1.11.2 | BSD-3-Clause |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| uvicorn | 0.58.0 | BSD-3-Clause |

前端直接依赖包括 React、React Flow、Lucide、Ajv 与 Vite。完整版本、来源、校验值和许可证字段见 [npm 锁文件](../web/package-lock.json)。生产构建生成 `web/dist/THIRD_PARTY_NOTICES.md`，保留随前端分发的声明。

运行和测试另用 PostgreSQL、Node.js、uv、Git、GNU Make 和 Google Chrome。仓库中没有这些程序的二进制文件，使用时按相应发行包的条件取得。
