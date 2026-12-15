# 技术规格说明书：妙记文字记录缺失时降级读取 AI 产物

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-15 |
| 变更窗口 | 2026-12-15 |
| 前置说明书 | `tsd/2026-11-25-minutes-transcript-error.md` |
| 对应 FSD | `fsd/2026-12-15-minutes-artifacts-fallback.md` |
| 关联服务 | backend；飞书 / Lark |
| 关联功能模块 | document_processing、crm/visit_records、crm/documents |

用户可见行为见对应 FSD。无数据库表结构改动或迁移，新增一项妙记 OAuth 权限及妙记 AI 产物降级读取逻辑。

## 1. 外部接口与权限

- 降级接口：`GET {base_url}/minutes/v1/minutes/{token}/artifacts`
  - 认证头：`Authorization: Bearer {access_token}`（沿用 `user_access_token`）
  - 官方文档：`https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/minutes-v1/minute/artifacts`
- OAuth Scope（`url_type == "minutes"`）：
  - 原有：`minutes:minutes:readonly`、`minutes:minutes.transcript:export`
  - 新增：`minutes:minutes.artifacts:read`
  - 上线前提：对应飞书 / Lark 应用后台需先开通并发布 `minutes:minutes.artifacts:read`；存量 Redis 缓存的旧 `user_access_token` 过期（默认 2 小时）或重新授权后生效。

## 2. 代码落点

| 职责 | 位置 |
| --- | --- |
| 妙记读取编排 | `backend/app/platforms/base/lark_client.py` 的 `BaseLarkClient._get_minutes_content`。先调 `_get_minutes_transcript`，仅在返回 `None` 时降级调用 `_get_minutes_artifacts` |
| 逐字稿导出 | 同文件 `_get_minutes_transcript`。沿用 `GET /minutes/v1/minutes/{token}/transcript`，要求 `content.strip()` 非空 |
| AI 产物读取 | 同文件 `_get_minutes_artifacts`。调用 `GET /minutes/v1/minutes/{token}/artifacts`，校验 `code == 0`，失败或异常记录状态码与响应体预览并返回 `None` |
| AI 产物格式化 | 同文件 `_format_minutes_artifacts`。将 `data` 中非空的 `summary`、`minute_chapters`（`title`、`summary_content`）、`minute_todos`（`content`、`assignees`、`is_done`）、`keywords`、`transcript` 拼接为 Markdown 文本；全部为空时返回 `None` |
| 授权范围与失败文案 | `backend/app/services/document_processing_service.py`：`generate_auth_response` 追加 `minutes:minutes.artifacts:read`；`MINUTES_TRANSCRIPT_UNAVAILABLE_MESSAGE` 更新为「未能读取该妙记的文字记录及智能纪要，请改用文档链接」 |
| 单测 | `backend/tests/test_document_processing_service.py` |

## 3. 不改的路径

- 返回的 `document_type` 保持 `{platform_name}_minute`，`visit_records/router.py` 和 `documents/router.py` 调用契约不变。
- `doc` / `docx` / `wiki_node`、钉钉会议号、钉钉听记与本地文件的读取逻辑和错误文案不变。
- 不额外请求 `minutes:minutes.basic:read`，也不调用妙记基础信息或 VC 纪要文档接口。
