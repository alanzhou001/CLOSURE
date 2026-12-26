# T17 本机协议桥

桥用于隔离工作树中的公开 `mean.py` 单行修复练习。Codex 走 Responses 协议，Claude Code 走 Messages 协议。两者只连接本机临时端口。网关另行批准并计量一次受控的模型 API 调用。桥没有模型凭据或通用代理接口。

## 一次任务如何接线

1. 可信执行器使用 `HostBridge(kind, providers.PATCH_PROMPT, send, model=cfg.model, upstream_model=gateway.MODELS[provider])` 上下文。发送函数签名为 `send(prompt: str) -> str`。它必须在实际出站前核对本次许可、策略、预算、暂停和超时，再经既有网关执行 `host` 操作。DeepSeek 返回原始 unified diff。OpenAI 使用受限 JSON 返回整行替换源码，网关以 `difflib.unified_diff` 对原行机械生成补丁。两条路径都按模型输出逐字传递改动，不会代写或修正答案。
2. 每个宿主及每次尝试使用新的实例。设置 `HostConfig` 的 `provider="gateway"`、`endpoint_port=bridge.port`、`endpoint_nonce=bridge.nonce`、`bridge_token=bridge.token`。Codex 的 base URL 是 `bridge.base_url + "/v1"`，Claude Code 的 base URL 是 `bridge.base_url`。令牌只交给对应 CLI 的临时环境。不得把原始环境、请求、路径、系统提示、CLI 会话或令牌写入证据。
3. `model` 校验宿主内部的请求标识，可与真实提供商的模型不同。响应中的模型取 `upstream_model`。例如使用 Claude Code 协议连接 DeepSeek 时，报告要同时标明 CLI 和真实提供商，不能据此宣称调用了 Anthropic 模型。
4. 宿主拿到回答后独立校验补丁，执行获准的本地检查，记录补丁、测试结果及原目录不变证据。桥接成功只代表一次协议交付。宿主版本、进程隔离、验证结果、网关账本和故障恢复须分别验收。

## 最小数据与单次授权

监听地址固定为 `127.0.0.1`，绑定系统分配的端口，不查 DNS。必须满足同一实例的 Host、随机路径及独立随机令牌三项。只接受带长度的 UTF-8 JSON POST，最大 1 MiB。拒绝代理、Origin、压缩、升级、重复凭据、重复键、额外路径或跨实例请求。仅开放以下路由。

| 宿主 | 路由 | 身份 |
| --- | --- | --- |
| Codex | `/<nonce>/v1/responses` | Bearer |
| Claude Code | `/<nonce>/v1/messages`，也接受 `?beta=true` | Bearer 或 x-api-key，二选一 |

最后一个用户文本块必须与 `providers.PATCH_PROMPT` 逐字相同。不会修剪空白、拼接消息或从工具描述及系统提示中寻找授权。拒绝重复公开提示、助手历史、工具结果和关联历史响应的请求。CLI 附带的宿主环境上下文和工具定义不会进入上游。回调的唯一输入来自本地常量。所有返回文本均由 `hosts.apply_patch` 在内存中对 `providers.SOURCE` 校验，拒绝其他路径、源码不匹配、重复文件、控制字符、无效 hunk 或与桥凭据相关的文本。桥不执行模型输出。

授权后的首个有效请求在进入回调前原子消耗机会。并发、重放、网关异常或错误补丁不会带来第二次出站。关闭监听时尚未完成的回调会被标为 `bridge_closed`，其迟到回答不再交给宿主。关闭本地连接不能证明上游未收到请求，网关仍须独立结算或保留未知状态。

## 响应与证据

非流式返回单条助手文本。流式先等待上游完整回答并通过补丁校验，再按 [Responses 事件规范](https://developers.openai.com/api/reference/resources/responses/streaming-events) 或 [Messages 流式规范](https://platform.claude.com/docs/en/build-with-claude/streaming) 编码 SSE。一次 delta 携带完整补丁，结束事件分别是 `response.completed` 与 `message_stop`。这类本机重编码没有首 token 延迟或真实生成速度的含义。

每个 HTTP 回答带 `X-Closure-Source: local_protocol_bridge`。桥生成的响应 ID 只供本地关联。上游 token、费用及回执只从网关取得。Responses 的 `usage` 留空，Messages 的 `usage` 为空对象。此兼容范围只针对本项目的一轮文本交付，不能替代完整提供商 SDK。

可持久化 `bridge.report()`，其中 `accepted` 表示一次回调机会已被消费，`completed` 表示本地 HTTP 回答发送完成，`streamed` 表示输出格式。其余字段为宿主、协议、`source=local_protocol_bridge`、`metering=upstream_only` 与错误分类，不含正文、令牌或地址。

| 错误 | 应核对 |
| --- | --- |
| transport_rejected、body_rejected | 端点、认证、编码、帧长和 JSON 形状 |
| model_rejected、prompt_rejected | 内层模型名、用户文本逐字匹配及额外轮次 |
| gateway_failed、invalid_patch | 外层网关结果和授权文件校验。禁止自动重试 |
| host_disconnected、bridge_closed | 进程退出时间与网关账本。不得据此冲销费用 |

离线验证使用 `.venv/bin/python -m pytest -q tests/test_m2_bridge.py`。这些测试在本机回环上发起 HTTP 请求，使用内存回调验证协议，不启动 CLI，不连接模型。仅在具有独立的真实宿主与网关记录时才能报告相应实机结果。
