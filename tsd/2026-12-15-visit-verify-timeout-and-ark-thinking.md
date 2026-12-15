# 技术规格说明书：拜访记录质量评估超时可配置与 Ark LLM thinking 开关及观测日志

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-15 |
| 变更窗口 | 2026-12-15 |
| 对应 FSD | `fsd/2026-12-15-visit-verify-timeout-and-ark-thinking.md` |
| 关联服务 | backend |
| 关联功能模块 | `crm/visit_records`、`utils/ark_llm`、`core/config` |

用户可见行为见对应 FSD。无数据库表结构改动或迁移，无前端接口协议变化。本次针对 `POST /api/v1/crm/visit_record/verify` 在较慢上游模型（如默认开启深度思考的模型）下频繁触发 20s 硬超时的问题，将超时时间配置化并放宽默认值，同时为统一 LLM 封装 `call_ark_llm` 增加 `thinking` 开关与耗时/用量观测日志。

## 1. 新增配置项（`backend/app/core/config.py`）

| 环境变量 | 类型 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS` | `float` | `60.0` | `POST /crm/visit_record/verify` 主质量评估任务超时（秒），下限保护 `1.0`；超时后软降级返回「AI评估超时，请重试」 |
| `CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS` | `float` | `30.0` | `POST /crm/visit_record/verify` 辅助任务（风险/拜访方式抽取）总预算超时（秒），下限保护 `1.0`；按请求起始时刻 `started_at` 计算剩余预算 |
| `ARK_THINKING_TYPE` | `str` | `""` | `call_ark_llm` 全局深度思考开关。空串 / `default` / `none` 表示不传 `thinking` 字段（沿用模型默认）；`disabled`（兼容 `false` / `0` / `off`）传 `{"thinking": {"type": "disabled"}}`；`enabled`（兼容 `true` / `1` / `on`）传 `{"thinking": {"type": "enabled"}}`；`auto` 传 `{"thinking": {"type": "auto"}}`；未知取值记录 warning 并省略该字段 |

## 2. 行为与接口细节

### 2.1 `POST /crm/visit_record/verify` 超时预算控制
- 读取 `settings.CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS`（默认 60s）与 `settings.CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS`（默认 30s），替代原先硬编码的 `20.0` / `12.0`。
- 主评估（`quality_future`）与辅助抽取（`aux_future`）在 `ThreadPoolExecutor(max_workers=2)` 中并行提交；同时记录 `started_at = time.monotonic()`。
- 等待 `aux_future` 时使用剩余预算 `aux_remaining = max(0.0, aux_timeout_seconds - (time.monotonic() - started_at))`：
  - 若 `aux_future` 已完成，即使 `aux_remaining == 0.0` 仍立即取回并保留抽取结果；
  - 若 `aux_future` 尚未完成且已超过自身预算，立即软降级为空，避免与主评估串行叠加等待。

### 2.2 `call_ark_llm` 深度思考开关与观测日志
- 函数签名扩展为 `call_ark_llm(prompt: str, temperature: float = 0.3, thinking: Optional[str | bool] = None) -> str`，向后完全兼容。
- 优先级：调用侧显式传入的 `thinking`（`str` 或 `bool`）优先于全局 `settings.ARK_THINKING_TYPE`；`thinking is None` 时读取全局配置。
- 仅在归一化后非 `None` 时向请求体写入 `"thinking": {"type": thinking_type}`；默认空配置下不改变现有请求体，避免不支持该字段的上游模型报错。
- 每次调用完成后记录一条 `INFO` 观测日志（响应缺少 `choices` 时记录带 `model` 与 `elapsed` 的 `WARNING`）：
  `Ark LLM completed: model=... thinking=... elapsed=...s prompt_chars=... content_chars=... reasoning_chars=... prompt_tokens=... completion_tokens=... reasoning_tokens=... total_tokens=...`
  - `reasoning_tokens` 优先取 `usage.completion_tokens_details.reasoning_tokens`，回退 `usage.reasoning_tokens`；
  - `reasoning_chars` 取 `message.reasoning_content` 字符长度。

## 3. 代码落点

| 职责 | 位置 |
| --- | --- |
| 超时与 thinking 配置项 | `backend/app/core/config.py`（`CRM_VISIT_RECORD_VERIFY_QUALITY_TIMEOUT_SECONDS`、`CRM_VISIT_RECORD_VERIFY_AUX_TIMEOUT_SECONDS`、`ARK_THINKING_TYPE`） |
| 拜访评估超时读取与剩余预算 | `backend/app/api/routes/crm/visit_records/router.py` 的 `verify_visit_record` |
| thinking 归一化、请求组装与观测日志 | `backend/app/utils/ark_llm.py` 的 `_resolve_thinking_type`、`call_ark_llm` |
| 单元测试 | `backend/tests/test_visit_record_verify_optimization.py` |

## 4. 不改的路径

- `POST /crm/visit_record/verify` 请求/响应结构与软降级文案不变（超时仍返回 `code=0`，质量等级为空串，不写入 `不合格`）。
- `process_visit_record_content_reliable` 与 `assess_quality_batch` 的内部并行逻辑与质检提示词不变。
- 未配置 `ARK_THINKING_TYPE` 的环境请求体与之前完全一致。

## 5. 验证

- 单元测试：`cd backend && DSPY_CACHEDIR=/tmp/dspy_cache .venv/bin/pytest tests/test_visit_record_verify_optimization.py -v`（**13 passed**）。
- 上游联调实测：
  - `aiping.cn` / `DeepSeek-V4-Flash-0731`：默认不传 `thinking` 时返回 `reasoning_tokens=215 / reasoning_chars=777`，耗时 `2.64s`；传入 `thinking={"type": "disabled"}` 后返回 HTTP 200，`reasoning_tokens=0 / reasoning_chars=0`，耗时 `0.90s`。
  - 火山方舟 `ark.cn-beijing.volces.com` / `ep-20260807151127-l88dw`：默认与 `thinking={"type": "disabled"}` 均正常返回 HTTP 200。
