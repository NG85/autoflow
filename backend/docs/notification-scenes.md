# 推送场景：资格路由 + 默认可收 + 可关掉

销售个人日报、公司/部门日周报 **都不是开放订阅**。身份决定谁有资格；有资格的人默认接收，可以自己关掉。关掉不会把名单让给别人。同一槽位可以配置不同报告形态（统计卡 / 周拜访报告），各形态独立开关。公司/部门今日重点是独立 scene，不跟对应日报共用资格集。

## 企微（Sia bot）

OAuth `provider=wecom` 时，个人推送经 Sia `POST {WECOM_PUSH_BASE_URL}/api/v1/webhook/wecom/push` 转发智能机器人消息（**不是**应用 `message/send`）。OAuth 权限 API 直接读 `openId`（由 OAuth 服务用 userid 回填）；本地档案仍优先 `open_id`，空则回退 `user_id_in_platform` / `union_id`。有 BASE_URL 即可推；`WECOM_PUSH_TOKEN` 可选（对齐 Sia 未配则放行）。用户须先与 Sia 单聊过。**带超链的企微推送**发 `template_card`（`text_notice`）：今日重点 / 拜访 lite / 例会复盘 / 评论族 / review session / 销售任务创建 / 当日无跟进提醒，以及含链或 markdown 的通用 `platform_notification`。正文纯文本；主入口 `jump_list`（≤3），次要入口 `horizontal` 左灰短标签 + 右蓝说明（key≠value，≤6）；`card_action` 整卡进主入口。纯文本无链仍可 markdown。本服务不维护 Bot WS。



## 运维抄送与演示旁路

两条旁路互不影响，失败不影响主推送、不计费。说明书：`fsd/2026-11-17-ops-demo-cc.md`、`tsd/2026-11-17-ops-demo-cc.md`。

| 通道 | 配置前缀 | 用途 |
|------|----------|------|
| 运维抄送 | `OPS_CC_*` | 产品后门；`OPS_CC_SCENES` 控制 scene（默认公司日/周报 + CXO 今日重点） |
| 演示旁路 | `DEMO_CC_*` | 演示环境镜像；`DEMO_CC_EVENTS` 可按 source 收窄；**不含拜访主卡** |

OPS/DEMO 各用一套通用项：`APP_ID` / `APP_SECRET` / `USER_IDS` / `CHAT_IDS` / `BASE_URL` / `TOKEN`（语义随 `PROVIDER`）。企微旁路用各自的 `*_BASE_URL`，不回落租户 `WECOM_PUSH_*`。

**拜访主卡**要进演示群：在部门群绑定（`/notification/group-bindings`）里加 `review` / `review_visits` / `all` 等类型的群，不要指望 `DEMO_CC`。

演示旁路已挂：报告 KPI（经个人通道）、销售任务、日/周 Markdown（有正文）、公司/销售/团队今日重点、例会复盘、评论族、短文本通知。部门 KPI 若已配 review 群则主推只打群（群本身即指定群）。

相关代码：

- 场景目录：`app/services/notification_scene_catalog.py`
- 日周报变体：`app/services/report_push_policy.py`（SiteSetting `report_push_policy`）
- 场景登记册：`app/services/notification_registry.py`；发送记录：`app/services/notification_deliveries.py`（表 `notification_deliveries`）
- 预览：`GET /notification/scenes`、`GET /notification/scenes/{scene}`、`GET /notification/target-kinds`（`notification:scenes:view`）、`GET /notification/preview`（`notification:scenes:preview`）
- 用户开关：`GET/PUT /notification/preferences`
- 日拜访报告 Markdown：`POST /notification/push` `type=daily_visit_report`（读 `crm_department_daily_summary`；公司/部门）
- 一线销售今日重点：`POST /notification/push` `type=sales_today_highlights`（读 `crm_skill_extract_items`；仅本人）
- 销售负责人今日重点：`POST /notification/push` `type=department_today_highlights`（读负责人 USER 粒度 `TODAY_INTERVENTION` 与 `crm_entity_insight` 报告；仅部门负责人，不进群）
- 周拜访报告 Markdown：`POST /notification/push` `type=weekly_visit_report`（读 `crm_weekly_followup_summary.report_kind=visit_report`；公司/部门）
- 本次拜访商机评估：`POST /notification/push` `type=visit_opportunity_review`（Aldebaran 传入 `record_id` 与 Markdown。开关 `VISIT_OPPORTUNITY_REVIEW_PUSH_ENABLED`，默认关闭；关闭时返回 `skipped`，不解析接收人、不发送。打开后接收人与 `visit_record_card` 相同：记录人、汇报上级、协同人、抄送，以及会收拜访卡片的部门群。不改拜访卡片推送状态。说明书：`fsd/2026-11-20-visit-opportunity-review-push.md`、`tsd/2026-11-20-visit-opportunity-review-push.md`）
- 例会复盘抽取卡片：`POST /notification/push` `type=leader_meeting_review_card`（Aldebaran 抽取成功后调用。正文是 `bi_reports.report_content.summary`。负责人和提交人按渠道另放：飞书是总结上方的普通行，写成「负责人：姓名」「提交人：姓名」；钉钉是总结上方的同一行引用；企微是无链接横栏。提交人不是同一人且查到姓名时才出现。后面蓝链「完整复盘报告」打开 `/v2/business/leader-meeting-review/{report_id}`。飞书按钮是待办候选、经营事项，待办候选在前。抽取页查询仍返回这两类。给 `owner_id` 发卡；带了不同的 `creator_id` 时再给提交人发一张。字段与返回见 `fsd/2026-11-06-leader-meeting-review-todo-candidates.md`）
- 例会管理评价卡片：`POST /notification/push` `type=leader_meeting_review_cxo_card`（Aldebaran 管理评价落库后调用。开关 `LEADER_MEETING_CXO_CARD_PUSH_ENABLED`，默认关闭；关闭时返回 `feature_disabled`，不解析接收人、不发送。抽取查询不受开关影响。正文先写原例会负责人，再写 `crm_entity_insight.summary`，链接「完整评价报告」打开原例会报告页并选中「管理评价」（`/v2/business/leader-meeting-review/{report_id}?tab=management`）。底部按钮是管理方法建议。收件人与 CXO 今日重点相同：策略名单优先，没配名单时走公司日报接收人。请求里的 `recipient_user_ids` 是本地 user_id，只能收窄。全文由 base-api 提供。抽取查询是 `GET /crm/leader-meeting-reviews/cxo/{insight_id}/extracts`，只有 CXO 今日重点的接收人能查看，不返回管理评价全文。页面对接见 `backend/docs/leader-meeting-review-frontend.md` 第 8 节。字段见 `fsd/2026-11-24-leader-meeting-cxo-card.md`）
- 偏好表：`notification_delivery_preferences`

拜访卡、未参加的 review 仍是实例路由，不加这种偏好层。旁观继续走 `notification_cc_rules`。群聊不走个人 opt-out。

---

## 资格从哪来

| scene | routing | preference | 谁有资格 | 用户能开关的 |
|-------|---------|------------|----------|----------------|
| `sales_daily` | instance | eligible_opt_out | 本人（OAuth `notification:daily_report_personal:receive`） | 关掉/打开自己的日报（含今日重点变体） |
| `department_daily` / `department_weekly` | eligible_set | eligible_opt_out | 该部门 leader + team receive；群走部门群绑定 | 只对自己负责的部门关/开 |
| `company_daily` / `company_weekly` | eligible_set | eligible_opt_out | OAuth `*:company:receive`（`kpi_card`） | 关掉/打开自己的公司日或周 |
| `company_daily` 的 `summary_md` | 同公司日报 | eligible_opt_out | 未指定时与定时任务相同（OAuth `notification:daily_report_company:receive`）；`recipient_user_ids` 指定后只发给这些人 | 关掉/打开这份 Markdown |
| `department_daily` 的 `summary_md` | 同部门日报 | eligible_opt_out | 该部门 leader + team receive；群走 `department_review`；`recipient_user_ids` 可覆盖 | 同上 |
| `department_highlights` | eligible_set | eligible_opt_out | 该部门负责人（不进群、不过 team receive） | 只对自己负责的部门关/开今日重点 |
| `company_highlights` | eligible_set | eligible_opt_out | 优先 `report_push_policy` 的 `recipient_user_ids`；未配置时与公司日报相同（OAuth `notification:daily_report_company:receive`） | 关掉/打开公司今日重点 |
| `today_highlights`（`sales_daily` 的变体） | 同销售日报 | eligible_opt_out | 本人 | 同上 |
| `weekly_visit_report`（公司/部门周报的 `visit_report` 变体） | 同槽位周报 | eligible_opt_out | 与同槽位周报同一资格集 | 同上 |
| `visit_record` | instance | none | 录入人 / 协同 / 上级 / cc / 群 | 无；旁观用 cc_rules |
| `review_session` | instance | none | CRMReviewAttendee | 无 |

实际个人收件人 = **资格名单 − 该 scene/variant/部门上 opted_out 的人**。无资格的 toggle 返回 403。

变体上的 `recipient_user_ids`：日周报 Markdown（`summary_md` / `visit_report`）未写时与对应定时任务同一套收件人；写了就只发给这些人，部门群也不再替代个人（预览 `reasons` 含 `variant_override`）。`company_highlights` 写了 `recipient_user_ids` 时这就是资格集本身（预览 `named_recipient`）；没写时与公司日报接收人相同（预览 `oauth_receive`）。名单上的人默认接收，同样可以关掉。

---

## 预览

```
GET /notification/preview?scene=sales_daily&variant=kpi_card
GET /notification/preview?scene=company_weekly&variant=kpi_card
GET /notification/preview?scene=company_daily&variant=summary_md
GET /notification/preview?scene=department_daily&variant=summary_md&department_id=...
GET /notification/preview?scene=department_weekly&variant=visit_report&department_id=...
GET /notification/preview?scene=company_highlights
GET /notification/preview?scene=department_highlights&department_id=...
GET /notification/preview?scene=visit_record&variant=visit_card&record_id=...
```

需登录，且当前用户具备 OAuth `notification:scenes:preview`。不发送。返回 `eligible[]`、`will_send[]`（有 open_id 且未 opt-out）、`opted_out[]`、`groups[]`、`enabled`、跳过原因。资格解析复用现有 `get_recipients_for_*`。

目录 `GET /notification/scenes` 需 `notification:scenes:view`。这两码是功能门控，**不是** receive 资格；有 `*:receive` 不代表能看名单。

---

## 场景登记册与发送记录

登记册是代码常量（`app/services/notification_registry.py`），不进数据库。它列出 `/notification/push` 的全部类型：上表 9 个场景，加上目录外 8 种（商机评估、例会复盘卡、例会管理评价卡、周跟进评论、拜访评论、销售任务创建、当日无跟进提醒、平台通知）。每个场景登记上下文、入口、总开关、可用的目的地类型、身份优先级、抑制规则、指定名单、请求名单、偏好、计费单位、能否进 OPS、是否用于页面授权。

只读接口，都需 `notification:scenes:view`：

| 接口 | 返回 |
|------|------|
| `GET /notification/scenes` | 全部登记场景。目录内场景保留原有字段（`routing`、`variants` 等），另加登记字段、`gates` 及其当前值、`gate_status`、`active_policy`（来源 `legacy` / `version` 和版本号）、`audience`（引用的受众 id 和生效版本号，用现行配置时版本为空） |
| `GET /notification/scenes/{scene}` | 上面这些，加上实际生效的策略体和受众体、按本场景收窄的策略 JSON Schema、本场景可用的目的地类型。`legacy_warnings` 始终给出现行配置编译时发现的问题（例如 `replaces` 写在 `groups` 下）：切换为 `legacy` 时实际发送仍按现行配置 |
| `GET /notification/target-kinds` | 目的地类型、参数 JSON Schema、能用它的上下文和场景 |

表 `notification_deliveries` 记录每次推送的每个目的地：发出、失败、被跳过各一行。现在接入了拜访卡片和商机评估：个人、review 群、简报群都记；被 review 群接替的个人记 `skipped`，`suppressed_by=review_group`。`batch_id` 由场景、变体、实体和 `trigger_key` 算出。拜访卡片的 `trigger_key` 是 `rev:{修订序号}`（首次推送为 0，partial_pushed 重推沿用原批次）；商机评估是 `report:{report_id}`，没有 report_id 时用一次性请求 id。写入失败只打日志，不影响推送和 `card_push_status`。群只记在这张表，不进 `recipients_count`。保留 `NOTIFICATION_DELIVERIES_RETENTION_DAYS` 天（默认 180，0 表示不清理），由 `purge_notification_deliveries` 按 `NOTIFICATION_DELIVERIES_PURGE_CRON`（默认每天 03:30）清理。说明书：`fsd/2026-12-02-notification-registry-deliveries.md`、`tsd/2026-12-02-notification-registry-deliveries.md`。

## 流水线、切换与批次重推

流水线按场景策略解析受众：门控 → 变体 → 目标（带作用域：全部 / 某部门可含子部门 / 某人，按记录人匹配）→ 合并（一人一份，取最新绑定平台）→ 抑制（`group_replaces_roles`、`group_replaces_all`）→ 偏好 → 计费 → 发送 → 记录。现在接入拜访上下文（拜访卡片、商机评估）、公司上下文（公司日报、公司周报、CXO 今日重点、例会管理评价卡，见下面「公司场景」）、部门上下文（部门日报、部门周报）和按人生成内容的场景（销售个人日报、团队今日重点，见下面「部门与个人场景」）。拜访卡片的定向重推（partial_pushed、批次重推）始终走现行路径。

生效策略：`notification_policy_versions` 里该场景 `is_active` 的版本；没有就用现行配置编译结果（`version` 为空）。`audience_ref` 先找 `notification_audience_versions` 里该受众的生效版本，没有再用现行配置编译出的受众（`visit_card`、`cxo`）。写版本见下面「策略与受众版本、抄送规则」。

切换（`notification_scene_cutovers`，没有行就是 `legacy`）：

| mode | 行为 |
|------|------|
| `legacy` | 现行路径发送 |
| `shadow` | 现行路径发送；流水线再解析一遍，与现行路径实际尝试的目的地按 (类型, id, 平台) 和呈现比对。差异写进 `notification_deliveries`，`mode=shadow`，`status` 为 `legacy_only` / `pipeline_only` / `presentation_mismatch`，`error` 写两边的身份和呈现。比对次数、有差异的次数记在切换行上，换 mode 时清零。比对出错只打日志 |
| `pipeline` | 流水线解析并发送，发送记录带 `policy_version`、`audience_id`、`audience_version` |

已知差异：身份被关掉、但此人同时命中别的身份时，现行路径先按优先级取身份再过滤，此人收不到；流水线按剩下的身份发。例如上级关闭且上级也是抄送，流水线按抄送发。切换前在影子差异里确认。

批次重推只重推可重试的失败个人，群不重推。名单取原批次的发送记录，不按当前策略重新解析；每人改投到最新绑定的可推送账号，没有账号的记失败且不再重试。消息内容用 `notification_delivery_payloads` 里该批次保存的请求内容重建（商机评估：正文、标题、投递形态；拜访卡片：任务、修订信息），与发送记录同期清理。不计费。拜访卡片批次是当前一版时按定向重推规则回写 `card_push_status`。

| 接口 | 权限 | 说明 |
|------|------|------|
| `POST /notification/preview` | `notification:scenes:preview` | body：`scene`、`variant`、`context.record_id`（拜访场景必填）、`context.department_name` 或 `context.department_id`（部门日报、周报必填其一）、`context.user_id`（销售个人日报、团队今日重点必填，内容主人的本地 user_id）、`context.recipient_user_ids`（只在请求名单可收窄的场景生效）、可选 `draft`（策略体）。返回会收到的人和群、被抑制的人及原因、退订的人（`opted_out`）、门控状态（公司场景变体关闭时 `closed_by` 含 `variant_disabled`）；带 `draft` 时返回草稿的结果、`active`（生效版本结果）和 `diff`（`added` / `removed` / `presentation_changed`）。草稿校验失败 422 并给出字段路径。原 `GET /notification/preview` 不变 |
| `GET /notification/deliveries` | `notification:deliveries:view` | 筛选 `scene`、`entity_type`+`entity_id`、`user_id`、`batch_id`、`status`、`start`/`end`；分页 `page`、`page_size`（≤200）。只返回 `mode=live` |
| `GET /notification/deliveries/batches/{batch_id}` | `notification:deliveries:view` | 批次全部行、各状态计数（同一目的地取最后一次）、可重试人数、是否有载荷、影子差异 |
| `POST /notification/deliveries/batches/{batch_id}/retry` | `notification:deliveries:retry` | 见上。没有载荷 409 `payload_missing`；场景不支持 409 `scene_not_supported` |
| `GET /notification/scenes/{scene}/versions` | `notification:scenes:view` | 策略版本历史 |
| `GET /notification/scenes/{scene}/cutover` | `notification:scenes:view` | 当前 mode、是否支持切换、比对计数、近 7 天差异行数和批次数 |
| `PUT /notification/scenes/{scene}/cutover` | `notification:policy:edit` | body：`mode`、`note`。未接入流水线的场景 422 |
| `GET /notification/shadow-diffs` | `notification:deliveries:view` | 影子差异行，筛选 `scene`、`status`、时间范围，分页 |

说明书：`fsd/2026-12-02-notification-pipeline-shadow.md`、`tsd/2026-12-02-notification-pipeline-shadow.md`。

## 部门群绑定与客户群

部门群存在表 `notification_group_bindings`，取代站点配置 `department_group_chats`。迁移时把旧配置原样导入（`notification_type` 换成 `group_type`：`visit_record`→`brief`，`department_review`→`review`，`department_review_visits`→`review_visits`，`department_review_reports`→`review_reports`，`all`→`all`），匹配规则不变：部门先按 id 再按名称，`include_children` 让父部门的群覆盖子部门。停用的绑定不参与匹配。表读不到（迁移没跑）时回退读旧配置。

平台条件：飞书、Lark、钉钉的 `client_id` 要等于当前应用 id；企微不看 `client_id`，配置了 `WECOM_PUSH_BASE_URL` 就匹配（以前企微群总被跳过）。

`PUT /admin/site-settings/department_group_chats` 返回 400，提示改用下面的接口；旧值仍可读。

| 接口 | 权限 | 说明 |
|------|------|------|
| `GET /notification/group-bindings` | `notification:scenes:view` | 筛选 `department_id`、`platform`、`group_type`、`enabled` |
| `POST /notification/group-bindings` | `notification:policy:edit` | body：`department_id` / `department_name`（至少一个）、`include_children`、`group_type`、`platform`、`client_id`（不填取当前应用）、`chat_id`、`name`、`enabled`。返回 `binding` 和 `impact` |
| `PATCH /notification/group-bindings/{id}` | `notification:policy:edit` | 只改传了的字段。停用的绑定不校验平台条件，导入的旧条目可以先停用再修正 |
| `DELETE /notification/group-bindings/{id}` | `notification:policy:edit` | 返回删掉的绑定和 `impact` |
| `GET /notification/entity-groups` | `notification:scenes:view` | 只读 `feishu_customer_group` 里 `status=active`、有 `chat_id` 的群。筛选 `entity_type`（`account` / `opportunity`，表里的 `customer` 视为 `account`）、`entity_id`、`customer_id`。没有这张表的租户返回空 |

`impact.added` / `impact.removed` 列出这次写入让哪些场景（拜访卡片、商机评估、部门日报/周报等）的哪个部门开始或不再推这个群。写操作记入 `notification_config_audit_logs`（前后值、操作人）。

客户群 / 商机群（目的地类型 `entity_group`，现在只有商机评估能用）：商机取请求里的 `opportunity_id`，没有就用拜访记录上的；客户取拜访记录的 `account_id`。`fallback_to_account=true` 时商机没有群就取客户群。群表没有平台字段，平台取本租户唯一配置了推送凭证的平台；没配或配了多个时这些群记 `skipped`，`error=platform_unresolved`。找不到群时预览的 `unavailable_targets` 写 `no_entity`。呈现固定 `markdown`。

说明书：`fsd/2026-12-02-notification-group-bindings-visit-cutover.md`、`tsd/2026-12-02-notification-group-bindings-visit-cutover.md`。

## 策略与受众版本、抄送规则

受众是可以被多个场景引用的一份名单规则（目标 + 抑制），存在 `notification_audience_versions`（`audience_id + version`，同一受众只有一个 `is_active`）。没有版本的受众用现行配置编译结果：`visit_card`（拜访卡片、商机评估）、`cxo`（公司今日亮点、例会管理评价卡）。

保存和生效分两步。保存草稿不影响发送，返回样本差异：拜访场景取最近 `sample_size` 条拜访（默认 10，最多 50）或 `sample_record_ids`，逐条比较生效版本和草稿会发给谁（`added` / `removed` / `presentation_changed`）；公司场景只有一个主体，按变体各比一次（`samples[].variant`）；部门场景取定时任务会推的部门（按名称排序前 `sample_size` 个）、按人场景取前 `sample_size` 个主人（团队今日重点取部门负责人，销售取在职且有推送账号的人），每个样本按变体各比一次（`samples[].department_name` / `user_id`、`variant`）；暂不支持预览的场景返回 `supported=false`。写版本带 `expected_version`（当前最新版本号，没有版本为 0），生效带 `expected_active_version`（当前生效版本号，用现行配置为 0），不一致返回 409 并给出当前值。校验失败 422，`detail.errors` 给字段路径。受众被用于页面授权的场景（`used_for_access`）引用时，改变名单的生效需要 `confirm_access_change=true`，否则 409 `access_change_unconfirmed`。比较名单前先补齐缺省值，复制出来的受众与现行配置算同一份。

切换为 `legacy` 的场景不按版本发送；生效接口的返回里带切换状态。

| 接口 | 权限 | 说明 |
|------|------|------|
| `POST /notification/scenes/{scene}/versions` | `notification:policy:edit` | body：`body`（策略体）、`expected_version`、`note`、`sample_record_ids`、`sample_size`。返回新版本号、`diff`、`access_change` |
| `POST /notification/scenes/{scene}/versions/{v}/activate` | `notification:policy:edit` | body：`expected_active_version`、`confirm_access_change`。回滚也用它。返回版本历史和切换状态 |
| `POST /notification/scenes/{scene}/fork-audience` | `notification:policy:edit` | body：`audience_id`、`name`、`expected_version`。把场景引用的受众复制成新受众，并生效一个引用新受众的策略版本；名单不变，之后改这个场景不再影响其他场景 |
| `GET /notification/audiences` | `notification:scenes:view` | 全部受众：生效版本、最新版本、名单、引用它的场景 |
| `GET /notification/audiences/{id}` | `notification:scenes:view` | 上面这些加版本历史 |
| `POST /notification/audiences` | `notification:policy:edit` | body：`audience_id`（小写字母、数字、下划线）、`name`、`context_type` + `body`，或 `copy_from`。第 1 版直接生效（还没有场景引用）。id 已存在 409 |
| `POST /notification/audiences/{id}/versions` | `notification:policy:edit` | body 同场景版本。名单要能被每个引用场景使用。返回 `scenes`、每个场景的 `diffs`、`access_change` |
| `POST /notification/audiences/{id}/versions/{v}/activate` | `notification:policy:edit` | 同场景版本生效 |

`PUT /admin/site-settings/visit_record_push_policy` 返回 400，提示改用上面的接口；旧值仍可读，切换为 `legacy` 的场景仍按它发送。那 10 家把 `replaces` 写在 `groups` 下的租户保持现在实际生效的缺省接替，场景详情的 `legacy_warnings` 里提示，租户自行用新接口修正。`report_push_policy`（日报、周报、今日亮点、CXO 卡）同样已停写，见「日/周报变体」。

抄送规则（`notification_cc_rules`）不做版本，直接改。`event_type` 存场景 id，现在只有 `visit_record`（拜访卡片和商机评估共用），旧值 `visit_record_card` 已迁移改名，读取时仍认。

| 接口 | 权限 | 说明 |
|------|------|------|
| `GET /notification/cc-rules` | `notification:scenes:view` | 筛选 `scene`、`scope_type`、`enabled`。每条带 `recipient_user_ids` |
| `POST /notification/cc-rules` | `notification:policy:edit` | body：`scene`（默认 `visit_record`）、`scope_type`（`user` / `department` / `global`）、`scope_user_id`、`scope_department_id`、`include_children`、`priority`、`enabled`、`description`、`recipient_user_ids`（非空，随规则一起提交）。与范围无关的字段会被清掉。用户不存在、范围字段缺失、场景不支持抄送时 422 |
| `PATCH /notification/cc-rules/{id}` | `notification:policy:edit` | 只改传了的字段；传 `recipient_user_ids` 就整体替换接收人 |
| `DELETE /notification/cc-rules/{id}` | `notification:policy:edit` | 连接收人一起删 |
| `GET /notification/cc-rules/match` | `notification:scenes:view` | 参数 `recorder_user_id`、`scene`、`recorder_department_id`（不传查主部门）。返回命中的规则和合并后的抄送名单（每人的 `cc_scope`、平台、能否送达） |

写操作返回 `rule` 和 `impact`（引用这组规则的场景、`recipients_added` / `recipients_removed`、范围是否变化），并记入 `notification_config_audit_logs`（`target_type=cc_rule`）。

说明书：`fsd/2026-12-02-notification-policy-audience-write-apis.md`、`tsd/2026-12-02-notification-policy-audience-write-apis.md`。

## 公司场景（流水线、计费段与旁路段）

公司日报（`kpi_card`、`summary_md`）、公司周报（`kpi_card`、`visit_report`）、CXO 今日重点（`today_highlights`）、例会管理评价卡都可以切换 `legacy` / `shadow` / `pipeline`。切换按场景，同一场景的变体一起切。

现行配置编译出的策略：

| 场景 | 场景受众 | 变体自己的受众 |
|------|----------|----------------|
| 公司日报 | `oauth_permission` `notification:daily_report_company:receive` | `summary_md`：`named_users`（`report_push_policy` 的 `recipient_user_ids`），名单为空时 `fallback_permission` 同上权限 |
| 公司周报 | `oauth_permission` `notification:weekly_report_company:receive` | `visit_report`：同上，回退周报权限 |
| CXO 今日重点 | `audience_ref: cxo` | 无 |
| 例会管理评价卡 | `audience_ref: cxo` | 无 |

策略体里每个变体可以写 `audience`（只支持内联），不写就用场景受众；发送记录里这类受众记为 `audience_id=inline`。策略版本里没写某个变体的 `enabled` 时沿用 `report_push_policy` 的开关。`pipeline` 模式下变体开关读生效策略，其余模式读 `report_push_policy`。

解析规则与现行一致：`oauth_permission` 取权限持有人（同一人只留最新绑定的账号）；`named_users` 名单不为空时只发名单（名单里没有可推送账号的人发不出去），为空时取 `fallback_permission`。CXO 今日重点和例会管理评价卡的请求名单只能收窄：名单先按请求过滤再查账号，权限持有人按 user_id 过滤；收窄后没人返回 `no_recipients`，有人但都没账号返回 `no_open_id`。退订按公司级（部门为空）过滤，例会管理评价卡不扣退订。

发送记录：四个场景每次发送都写 `notification_deliveries`（所有模式）。公司日报、周报、今日重点 `entity_type=company`、`entity_id=company`，`trigger_key` 是日报日期 / 周报结束日 / 今日重点日期；例会管理评价卡 `entity_type=leader_meeting_insight`、`entity_id` 是洞察 id、`trigger_key` 是报告日期。退订的人记 `skipped`、`suppressed_by=opted_out`。今日重点按人计费成功的行 `billed=true`。公司场景不支持批次重推（409 `scene_not_supported`），失败行 `retryable=false`。

影子：现行路径发完后，流水线按生效策略（含偏好）再解析一遍，与实际尝试的个人比对，差异写法同拜访场景。

计费段与旁路段由登记册声明（场景详情的 `billing`、`bypass`）。日报、周报不论以卡片还是 Markdown 发出，都计对应的报告费：同一场景的各变体共用一个计费场景和 trace_key，计费 trace 是确定性的，所以同一公司或部门每期最多计一次。

| 场景 | 计费（`per_context`） | 哪些发送会计费 |
|------|------------------------|----------------|
| 公司日报 | `crm_sales_team_company_daily`，`company-daily:{date}` | `kpi_card` 有人收到且当天有跟进（统计任务上报）；`summary_md` 有人收到且有正文 |
| 公司周报 | `crm_team_weekly_report`，`weekly-company:{end_date}` | `kpi_card` 有人收到且周报已生成（周报任务上报）；`visit_report` 有人收到且有正文 |
| 部门日报 | `crm_sales_team_department_daily`，`department-daily:{date}:{department}` | `kpi_card` 有人收到且当天有跟进；`summary_md` 有人收到且有正文 |
| 部门周报 | `crm_team_weekly_report`，`weekly-department:{end_date}:{department}` | `kpi_card` 有人收到且周报有数据；`visit_report` 有人收到且有正文 |

无跟进 / 未生成的短文本和 Markdown 的无记录占位都不计费。Markdown 计费的 `review_detail` 用 `REVIEW_REPORT_HOST`，操作人记 system。

发送前的计费检查与定时任务一致（登记册 `quota_check=true`）：卡片在日报 / 周报任务开头检查；`daily_visit_report`、`weekly_visit_report` 在变体开关之后、取数和发送之前检查。计费场景未开通时整次跳过，返回 `success=true`、`skip_reason=billing_scenario_disabled`；额度不足时整次不发，返回 `success=false`、`skip_reason=insufficient_quota`、`message` 为额度提示。未启用 AI 计费包（`CRM_BILLING_ENABLED=false`）时不检查；额度查询失败视为充足；`CRM_BILLING_ALLOW_INSUFFICIENT_QUOTA` 开启时额度不足也放行。CXO 今日重点按人计费：`crm_company_today_highlights`，发送前查额度（不足整次跳过），每人成功报一次 `cxo-today:{date}:{user_id}`。例会管理评价卡不计费。

| 场景 / 变体 | 旁路 |
|-------------|------|
| 公司日报 `kpi_card` | 卡片：运维抄送 (company_daily, kpi_card)、演示抄送 `company daily report`；无跟进短文本：只演示抄送 `company daily report empty text` |
| 公司日报 `summary_md` | Markdown：运维抄送 (company_daily, summary_md)、演示抄送 `company daily report`；无记录占位：不抄送 |
| 公司周报 `kpi_card` | 卡片：运维抄送 (company_weekly, kpi_card)、演示抄送 `company weekly report`；未生成短文本：只演示抄送 `company weekly report empty text` |
| 公司周报 `visit_report` | 同 `summary_md`，演示来源 `company weekly report` |
| CXO 今日重点 | 每次推送运维抄送、演示抄送 `company today highlights` 各一次 |
| 例会管理评价卡 | 不抄送 |

登记册的计费单位 `per_run` 改为 `per_context`（每个公司或部门每期一次）。

页面授权：CXO 今日重点页读 `company_highlights` 的生效受众，例会抽取查询读例会管理评价卡的生效受众，不看切换模式；名单里的人不要求有可推送账号，不扣退订。CXO 今日重点页仍对公司级角色放行。

已知差异（保持现状）：公司日报、周报的 `kpi_card` 不看 `recipient_user_ids`，而旧预览（`GET /notification/preview`）会应用名单；销售个人 `kpi_card` 推企微仍失败；各场景对停用用户的过滤不一致（名单查账号时只取在职，权限持有人以 OAuth 返回为准）。

说明书：`fsd/2026-12-02-notification-company-scenes-pipeline.md`、`tsd/2026-12-02-notification-company-scenes-pipeline.md`。

## 部门与个人场景（流水线）

部门日报（`kpi_card`、`summary_md`）、部门周报（`kpi_card`、`visit_report`）、销售个人日报（`kpi_card`、`today_highlights`）、团队今日重点（`today_highlights`）都可以切换 `legacy` / `shadow` / `pipeline`。

新目标角色 `instance_role` 的 `department_leader`：本部门负责人（调用方给的负责人优先，否则 OAuth 部门负责人，再回退档案负责人，同一人只留最新绑定的账号）。`instance_role` 可带 `require_permission`，只保留持有这个接收权限的人。

现行配置编译出的策略：

| 场景 | 场景受众 | 变体自己的受众 |
|------|----------|----------------|
| 部门日报 | `department_leader` + `require_permission` 团队日报接收权限；`department_group`（review，`review_scope=report`）；抑制 `group_replaces_all` | `summary_md`：`report_push_policy` 写了 `recipient_user_ids` 时只有 `named_users`（不发群），没写就用场景受众 |
| 部门周报 | 同上，权限换成团队周报接收权限 | `visit_report`：同上 |
| 团队今日重点 | `department_leader`（不要求权限、不进群） | 无 |
| 销售个人日报 | `self` | `kpi_card`：`self` + `require_permission` 个人日报接收权限 |

部门场景的解析与现行一致：先扣退订（按本部门），有 review 群时负责人记为被群接替（`skipped`、`suppressed_by=review_group`），只发群。部门 kpi_card 按部门名称查群、退订按名称对应的部门 id；Markdown 按请求里的部门 id 查群、退订按该 id。生效策略去掉 `group_replaces_all` 时群和负责人都发。

按人生成内容的场景：每份内容只属于一个人（销售本人，或团队卡对应的负责人），接收人只能是这个人。流水线模式下，生效策略决定变体开关，以及这个人的角色在不在受众里（作用域按此人档案里的部门匹配，`require_permission` 按此人查）；不在受众里的人记 `skipped`、`suppressed_by=not_in_audience`，团队今日重点、销售今日重点返回的 `skip_reason` 同名。退订只认本人、不分部门：团队今日重点按负责人一人一卡，需介入卡和拜访对照卡扣同一份退订（见「用户偏好」）。

发送记录：部门场景 `entity_type=department`、`entity_id` 是部门名称，`trigger_key` 是日报日期 / 周报结束日，群记一行（未发出的群记 `failed`）。按人场景 `entity_type=user`、`entity_id` 是主人 user_id，`trigger_key` 是日报日期 / 今日重点日期；今日重点按人计费成功的行 `billed=true`。不支持批次重推。

旁路：部门日拜访报告、周拜访报告改由登记册声明，与以前一致——有正文时运维抄送（受 `OPS_CC_SCENES` 控制，默认不含部门）和演示抄送 `department daily report` / `department weekly report`，无记录占位不抄送。部门 kpi_card、个人日报卡片、今日重点的抄送与计费不变。

`report_push_policy` 已停写，见「日/周报变体」。

说明书：`fsd/2026-12-02-notification-department-personal-pipeline.md`、`tsd/2026-12-02-notification-department-personal-pipeline.md`。

---

## 用户偏好

表 `notification_delivery_preferences`：`user_id + scene + variant + department_id`，`receive=false` 表示关掉。无行 = 接收。

- `variant` 空：该 scene 下全部变体
- `department_id` 空：公司级；部门日报 / 周报上表示关掉自己负责的全部部门
- 只有部门日报 / 周报按部门分开退订（场景目录 `preference_by_department`）。`department_highlights` 按负责人一人一卡，退订只认人、不看行上的部门，`PUT` 传了部门也只写空部门行

`GET /notification/preferences` 只列出 **自己有资格** 的项（销售只出现自己的日报及今日重点变体；部门 leader 会出现每个部门的部门日/周报，和一项 `department_highlights`（`department_id` 为空）；写进 `company_highlights.recipient_user_ids` 的人，或名单未配置时具备公司日报接收资格的人，才出现公司今日重点；写进 `company_daily.summary_md.recipient_user_ids` 的人才出现公司日拜访报告 Markdown）。`PUT` 无资格 403。

发送销售个人日报、公司/部门日周报的个人通道时会扣掉 opted_out；部门群仍按群配置发。

---

## 日/周报变体（report_push_policy）

SiteSetting 名：`report_push_policy`。未配置则各报告槽位仅 `kpi_card: true`；今日重点槽位默认关闭。

已停写：`PUT /admin/site-settings/report_push_policy` 返回 400，提示改用 `/notification/scenes/{scene}/versions`。旧值仍可读，场景在 `legacy`、`shadow` 时仍按它发送；要改开关或名单，发布策略版本并切到 `pipeline`。

槽位含报告：`sales_daily`、`company_daily` / `department_daily`、`company_weekly` / `department_weekly`；今日重点：`company_highlights` / `department_highlights`（销售个人今日重点仍写在 `sales_daily.today_highlights`）。

```yaml
report_push_policy:
  sales_daily:
    kpi_card: true
    today_highlights: false
  company_daily:
    kpi_card: true
    summary_md:
      enabled: true
      recipient_user_ids: ["<admin_user_uuid>"]
  department_daily:
    kpi_card: true
    summary_md: false
  company_highlights:
    today_highlights:
      enabled: true
      recipient_user_ids: ["<cxo_user_uuid>"]
  department_highlights:
    today_highlights: true
  company_weekly:
    kpi_card: false
    visit_report: true
  department_weekly:
    kpi_card: true
    visit_report:
      enabled: true
      recipient_user_ids: ["<user_uuid>"]
```

- `kpi_card` 关闭：定时任务仍跑统计，跳过发卡（销售个人日报、公司/部门日周报均适用）。
- `today_highlights`：
  - 销售个人：仍是 `sales_daily` 的变体，资格=本人。Cronicle 调 `POST /notification/push` `type=sales_today_highlights`，或由独立定时任务 `push_crm_today_highlights` 调用同一处理。`CRM_TODAY_HIGHLIGHTS_ENABLED` 控制是否挂上 beat，`CRM_TODAY_HIGHLIGHTS_CRON` 控制时刻，与日报任务、`CRM_DAILY_REPORT_FEISHU_ENABLED` 无关。计费走个人日报 SKU `sales_personal_daily_report`：发卡成功按人上报一条；SKU 关闭或额度不足则 skip。指定了 `report_date` 就用这一天，没指定则用北京时间当天。读 `crm_skill_extract_items` 里 `subject_type=USER`、`audience=sales` 的有效抽取。是否发出由 `sales_daily.today_highlights` 决定。卡片标题是「我的今日重点｜YYYY-MM-DD 周X」。主卡按优先级三态展示，始终只放最值得关注的 1 条：有立即处理时标题写「立即处理」且不跳转，展置信度最高的 1 条（要做的事及为什么；飞书和钉钉把为什么写成引用，企微放入正文），只有 1 条时出口是「查看详情」，多于 1 条时是「还有 X 条立即处理」（链到 `tab=immediate_today`）；无立即处理但有其他事项（如关键发现）时标题切换为「今日关注」（不带数量），展最高优先级 1 条摘要，出口为「查看今日其他重点」；均无事项时渲染「暂无重点事项」与通用推进提示（批量推送仍跳过空日）。客户、商机和绑定的任务名不出现在飞书/钉钉卡片正文。卡片不再平铺「关键发现」和「下周待确认」蓝链。周计划开启（`SALES_WEEKLY_PLAN_ENABLED=true`）后的开窗至锁定期间（默认周五至周日）自动展示「下周行动」板块（入口「下周计划」，打开 `/v2/weekly-plan/{period_key}`，例如 `/v2/weekly-plan/2026-W52`，优先使用开窗周期 `period_key`；周计划未开启或非开窗日不展示，避免跳转 404，不要求额外打开 `SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED`）。底栏每天（含周一）统一展示「本周执行情况」，包含三块入口：「任务」（本人、预计完成日在本周一到本周日、`status__in=IN_PROGRESS` 与 `PENDING`，含已逾期）、「拜访」（本人、本周一到本周日拜访列表）、「例会」（本周一到本周日例会复盘列表 `/v2/business/leader-meeting-review`）。定时任务发团队卡和一线卡；公司卡单独调度；负责人若当天有销售抽取，仍发这张一线卡，与团队卡并存。`unchanged` 风险不进卡。原「下周待确认」已下线，由周计划开窗期的「下周计划」入口替代（随 `SALES_WEEKLY_PLAN_ENABLED` 及开窗窗口自动展示）。两个区块（立即处理、关键发现）都空则跳过，不发空卡。可选 `recipient_user_ids`（OAuth id）；不传则发给当天有条目的全部一线销售。变体关闭、本人关掉、没有 open_id、SKU 关闭或额度不足都 skip（HTTP 仍 200）。不进部门群、不走 OPS_CC；演示环境开启 `DEMO_CC_*` 时可旁路镜像。结构化页数据：`GET /crm/today-highlights/sales`，只返回当前登录人。
  - 部门：独立 scene `department_highlights`，只推部门负责人，**不进** `department_review` 群，也不走团队日报的 receive 过滤。Cronicle 调 `POST /notification/push` `type=department_today_highlights`，或由同一独立定时任务 `push_crm_today_highlights` 调用。与部门日报的分支和群推送无关。指定了 `report_date` 就用这一天，没指定则用北京时间当天。可选 `recipient_user_ids`（OAuth id）；不传则发给当天有卡片的全部负责人。只发给部门负责人本人，不进部门群。是否发出由 `department_highlights.today_highlights` 决定。同一负责人的团队卡一天最多一张，标题是「团队今日重点｜日期」，不写部门名。销售个人与团队各自推卡：负责人若当天也有一线抽取，仍另收「我的今日重点」，不把个人立即处理折进团队卡。两边开关、关订、额度各自独立；团队卡只记团队日报，一线卡只记个人日报。需介入读 `crm_skill_extract_items` 里 `subject_type=USER`、`audience=leader` 的 `TODAY_INTERVENTION`，`subject_id` 是负责人 oauth id，不读一线销售抽取，也不按部门 id 上探。正文只展开置信度最高的一条介入：先写「销售：姓名」，有客户或商机时接在姓名后面，中间用「·」；然后是建议动作，情况说明放在后面。飞书和钉钉把情况说明写成引用，企微写成「原因：」。没有姓名就不写这一行。部门名不写在这条正文里。没展开的人不写「还有姓名」，只通过后面的「更多（N）」进入页面。正文后固定一个入口：只有这一条时是「查看」，还有别的时是「更多（N）」，链到 `/v2/department-highlights?date=&tab=leader_intervene`，不带 `department_id`。卡片正文标题写「团队今日需介入」（快照/接口仍可是「今日需介入」）。周一、周五在需介入后面再加一段拜访对照：周一是上一周（上周一到上周日），周五是本周（本周一到本周日）。成员按卡片上的部门名取在职档案。小节标题写「团队上周拜访」或「团队本周拜访」。这段先写「{部门名}总拜访 N 条」，口径与一线本周拜访相同。卡片上不写具体日期。负责人本人计入总数，不参与点名。拜访偏少指团队有人录入时这一周 0 条的人；全员都是 0 不点名。需关注偏多指销售视角复盘 severity=HIGH 至少 2 条，且不少于人均的两倍。没有要点名的人时，总数仍然保留；没有在职成员时不加这一段。周一这段末尾再跟蓝链「团队上周拜访」，打开同一周的拜访列表并带上卡片上的部门名。企微正文不保留这条蓝链，改放到跳转「上周拜访记录」。周五这段只写统计和点名，正文不再跟「团队本周拜访」蓝链，改由底栏「拜访」打开同一周拜访列表（同样带部门名）。没有在职成员时不加拜访对照段。底栏每天（含周一）写「团队本周执行」，入口是「任务」「拜访」「例会」。「任务」打开任务列表，筛预计完成日在本周一到本周日、状态 `status__in=IN_PROGRESS` 与 `status__in=PENDING`（含已逾期），**不带**负责人 `owner_name`；可见范围由任务页权限决定。「拜访」打开本周一到本周日的拜访列表，并带上卡片上的部门名。「例会」打开本周一到本周日的例会复盘列表。拜访对照后再跟三个报告入口，有 `crm_entity_insight` 匹配才出现：`entity_type=USER`、`entity_id` 是负责人 oauth id，和需介入抽取同一套人。都打开今日重点页 `/v2/department-highlights?date=&tab=`，不带 `department_id`：重点商机 `tab=key_deal_review`，团队人效 `tab=leader_efficiency_insight`，经营趋势 `tab=team_operating_trend`。卡片蓝链文案加「团队」前缀：「团队重点商机」「团队人效」「团队经营趋势」（本来就有「团队」的不加第二遍）。团队人效、经营趋势周一/周五展示，也是当天任务写出、当天用进卡片。卡片文案不带上周/本周。`period_key` 等于当天 `report_date`（YYYY-MM-DD）；需介入对应 `DAILY_LEADER_INTERVENE`，重点商机是 `KEY_DEAL_REVIEW`，团队人效是 `LEADER_EFFICIENCY_INSIGHT`，经营趋势是 `TEAM_OPERATING_TREND`。有需介入、拜访对照或报告入口就会发卡片；三者都没有才跳过，不发空卡。只有报告时先写标题「团队今日需介入」，再写「今天没有需介入事项，可以先看这些报告。」然后跟蓝链。报告入口后面，周二到周日固定一条「团队日报」，打开 `/v2/business/reports?tab=daily-team&date=`，日期是这张卡 `report_date` 的前一天。周一不放「团队日报」，改为「团队周报」，打开 `/v2/business/reports?tab=weekly-team&year=&week=`，年和周是 `report_date` 往前 7 天的 ISO 周年、周序。没有 host 时不放。飞书和钉钉上，报告入口与这条日报或周报仍是正文里的一行蓝链，底部是「团队本周执行」和「任务」「拜访」「例会」。企微跳转只放「查看」或「更多（N）」，再加「昨日日报」或「上周周报」。横栏先放重点商机、团队人效、经营趋势，再放团队本周执行的任务、拜访、例会。周一跳转里还有「上周拜访记录」。它不单独触发发卡。变体关闭、负责人关掉、没有 open_id、SKU 关闭或额度不足都 skip（HTTP 仍 200）。计费走团队日报 SKU `sales_team_daily_report`，发卡成功按人上报一条。不走 OPS_CC；演示环境开启 `DEMO_CC_*` 时可旁路镜像。重复调用会再发，由该定时任务或 Cronicle 一天一次。结构化页数据：`GET /crm/today-highlights/departments`，只返回当前登录人自己的需介入和报告，不按部门分段。页面字段见 `backend/docs/workbench-today-highlights-frontend.md`。
  - 公司：独立 scene `company_highlights`，优先用配置的 `recipient_user_ids`（本地 user_id）。没配名单时走公司日报接收人，即 OAuth `notification:daily_report_company:receive`。名单和公司日报都没有人则谁都不发。Cronicle 调 `POST /notification/push` `type=company_today_highlights`，或由 `push_crm_today_highlights` 以 `audience=company` 单独发。接口不按星期拒绝。开关是 `CRM_COMPANY_TODAY_HIGHLIGHTS_ENABLED`，时刻是 `CRM_COMPANY_TODAY_HIGHLIGHTS_CRON`，默认周一、三、五 08:00，不跟团队卡和一线卡的 `CRM_TODAY_HIGHLIGHTS_CRON`。是否发出由 `company_highlights.today_highlights` 决定。全体接收人同一张卡，标题「CXO今日重点｜日期」，不进部门群；发出时按 `OPS_CC_*` 抄送运维一次（含企微），白名单由 `OPS_CC_SCENES` 配置（默认 `company_daily,company_weekly,company_highlights.today_highlights`）；演示环境另可按 `DEMO_CC_*` 旁路一次。读 `crm_entity_insight`：`entity_type=DEPARTMENT`，`period_key` 等于推送日（业务日），和其他今日重点一样。公司人效是 `CXO_EFFICIENCY_INSIGHT`，重点商机盘点是 `CXO_KEY_DEAL_REVIEW`。公司级 `entity_id` 为 `__COMPANY__`。有正文的槽位才出现。周一另读 `crm_review_cxo_report`：`report_level=company`，`period` 为上个周日所在 ISO 周（如 2026-12-28 取 `2026-W52`）；找到则卡片第一块是「上周经营趋势」，正文放该报告 `summary`，链接打开 `/v2/business/weekly-insight?sessionId=&agent=insight`。其后仍是公司人效、重点商机盘点。没有这份报告就不加这块。飞书、Lark、钉钉每块摘要后跟「查看详情」，不再把报告名收成一行蓝链。底栏每天（含周一）写「公司本周执行」，入口是「任务」「拜访」「例会」：任务不带 `owner_name`，拜访不按部门收窄，例会打开本周一到本周日的例会复盘列表。飞书底栏是灰字标题加小按钮；钉钉底栏是加粗标题加一行蓝链。企微上周经营趋势和其余报告各占一个跳转，上周经营趋势排第一，整卡打开第一份，横栏放公司本周执行三项。公司人效、重点商机盘点的「查看详情」打开 `/v2/company-highlights?date=&tab=`，`date` 是推送日。公司人效 `tab=cxo_efficiency_insight`，重点商机盘点 `tab=cxo_key_deal_review`。两槽都空且没有上周经营趋势则不发空卡。可选 `recipient_user_ids` 只能从这次的推送接收人里收窄；名单没配时收窄的是公司日报接收人。变体关闭、关掉、没有 open_id、SKU 关闭或额度不足都 skip（HTTP 仍 200）。计费走团队日报 SKU `sales_team_daily_report`，发卡成功按人上报一条。结构化页：`GET /crm/today-highlights/company`。`biz_admin`、`sys_admin`、`executive` 和推送接收人能看，其他人得到空列表。页面字段见 `backend/docs/workbench-today-highlights-frontend.md`。
  - 目录与策略已预留，默认 `enabled: false`。
- `visit_report` 仅周报槽位。Cronicle / 外部服务 `POST /notification/push` `type=weekly_visit_report`：服务端按 `week_start`/`week_end`（都空则上一完整周）读 `crm_weekly_followup_summary`（`report_kind=visit_report`）的 `summary_content`，再按策略发 Markdown（飞书无模板卡 / post）。公司周报同样按 `OPS_CC_*` 抄送运维后门一次；部门周报默认不进 OPS（白名单不含部门）。公司/部门有正文时均可按 `DEMO_CC_*` 旁路。部门不传 `department_id`/`department_name` 时，部门范围与周报定时任务一致：OAuth 部门负责人（为空时回退本地档案里可推送的负责人）或配置了部门日报群的部门，按部门名称匹配汇总行。没有 Markdown 正文时仍发一条与定时任务相同的无记录说明，且不抄送运维/演示旁路。无名单 / 变体关闭会 skip（HTTP 仍 200）。**没有**独立的 `agent_markdown` 通道。
- `summary_md` 仅日报槽位（`company_daily` / `department_daily`）。Cronicle 调 `POST /notification/push` `type=daily_visit_report`：服务端按 `report_date`（默认北京时间昨天）读 `crm_department_daily_summary` 的 `summary_content`。公司未写 `recipient_user_ids` 时与定时任务相同（OAuth 公司日报资格），写了则只发给指定人；发出时按 `OPS_CC_*` 抄送运维后门一次。部门未指定时走负责人，配了 `department_review` 群则只发群；`recipient_user_ids` 指定后只发给这些人、不再发群。部门默认不进 OPS；公司/部门有正文时均可按 `DEMO_CC_*` 旁路。没有 Markdown 正文时仍发一条与定时任务相同的无记录说明，且不抄送运维/演示旁路。部门不传部门字段则部门范围与日报定时任务一致：OAuth 里有负责人的部门，或配置了部门日报群的部门，按部门名称匹配汇总行。无名单 / 变体关闭会 skip。
- 变体关了谁都不发；变体开了再按资格 ∩ 未关掉。

销售个人日报：形态开关与个人偏好正交——关统计卡则本人也收不到卡；开着统计卡时，本人仍可把自己的日报（或今日重点）关掉。公司/部门今日重点与对应日报的关订互不影响。

`weekly_visit_report` 字段：`scene`（company_weekly / department_weekly）、可选 `week_start`/`week_end`（都空则上一完整周），部门可选 `department_id` 或 `department_name`。不落库，只读已有 `visit_report` 行。

`daily_visit_report` 字段：`scene`（company_daily / department_daily）、`variant`（默认 `summary_md`）、可选 `report_date`（YYYY-MM-DD，默认北京昨天）、可选 `title` / `delivery` / 部门字段。Cronicle 示例：

```json
{"type": "daily_visit_report", "scene": "company_daily"}
{"type": "daily_visit_report", "scene": "department_daily"}
{"type": "sales_today_highlights"}
{"type": "department_today_highlights"}
{"type": "company_today_highlights"}
{"type": "weekly_visit_report", "scene": "company_weekly"}
{"type": "weekly_visit_report", "scene": "department_weekly"}
{"type": "leader_meeting_review_card", "report_id": "<report_id>", "owner_id": "<业务负责人 oauth id>", "creator_id": "<提交人 oauth id>", "report_date": "YYYY-MM-DD"}
{"type": "leader_meeting_review_cxo_card", "insight_ids": ["<crm_entity_insight.unique_id>"], "report_date": "YYYY-MM-DD", "source_report_id": "<原例会复盘 report_id>"}
```
