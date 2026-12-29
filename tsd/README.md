# 技术规格说明书（TSD）

本目录存放 Autoflow backend 的技术规格说明书。说明书由 AI 根据代码或设计生成，由本仓库负责人维护。

## 必要要素

每份文档开头写明：

| 要素 | 内容 |
| --- | --- |
| 作者 | 负责该功能的研发 |
| 时间 | 文档生成日期 |
| 关联服务 | 本仓库的 `backend`、`core`，以及这次改动依赖的外部服务 |
| 关联功能模块 | 对应代码模块，例如 `crm/today_highlights` |

技术规格写接口、数据、任务、权限和代码落点。用户可见行为写在 `fsd/`。

开发前应先有完备的 TSD，再按这份 TSD 实现。

## 怎么追加

已提交的说明书不再修改。功能增加或迭代时，新增一份 TSD，在新文档里指向上一份。

文件名与对应的 FSD 使用同一日期和范围，例如 `2026-10-19-release.md`。

## 当前文档

| 文件 | 范围 |
| --- | --- |
| `2026-10-10-autoflow-baseline.md` | `1582acf1`（2026-10-10）及之前 |
| `2026-10-19-release.md` | 2026-10-12 至 2026-10-19 |
| `2026-10-23-comment-edit.md` | 2026-10-23，拜访记录与周跟进评论可编辑 |
| `2026-10-27-leader-insight-reports.md` | 2026-10-27，负责人今日重点三个报告入口 |
| `2026-10-27-today-highlights-billing.md` | 2026-10-27，今日重点按对应日报计费点上报 |
| `2026-10-27-comment-im-applink.md` | 2026-10-27，评论推送链接走飞书 / 钉钉侧栏 |
| `2026-10-27-comment-notify.md` | 2026-10-27，评论提醒可指定接收人（含今日需介入） |
| `2026-10-29-leader-meeting-review-card.md` | 2026-10-29，例会复盘抽取卡片发给上传人 |
| `2026-10-30-comment-card.md` | 2026-10-30，评论卡片文案、回复原文与作者名 |
| `2026-10-30-leader-meeting-review-extract-read.md` | 2026-10-30，例会复盘抽取登录即可查看 |
| `2026-11-04-today-highlights-one-card.md` | 2026-11-04，今日重点一人一天一张卡 |
| `2026-11-04-today-highlights-monday-omits-daily-report.md` | 2026-11-04，周一今日重点不放日报 |
| `2026-11-05-leader-meeting-review-two-recipients.md` | 2026-11-05，例会复盘卡片发给负责人和提交人 |
| `2026-11-06-today-highlights-monday-weekly-report.md` | 2026-11-06，周一今日重点放上周周报 |
| `2026-11-06-leader-meeting-review-todo-candidates.md` | 2026-11-06，例会复盘卡片正文是会议总结和完整复盘报告 |
| `2026-11-09-visit-review-group-replaces.md` | 2026-11-09，拜访群可以不接替 leader |
| `2026-11-09-visit-recap-performance.md` | 2026-11-09，拜访复盘增加人员表现评价 |
| `2026-11-09-visit-collaborator-leader.md` | 2026-11-09，协同人与 leader 重复时取 leader |
| `2026-11-09-visit-recap-card-headings.md` | 2026-11-09，复盘卡里的业务推进和销售表现是小标题 |
| `2026-11-09-team-highlights-team-prefix.md` | 2026-11-09，团队今日重点标题和蓝链加「团队」前缀 |
| `2026-11-09-today-highlights-separate-cards.md` | 2026-11-09，今日重点恢复销售个人与团队各自推卡 |
| `2026-11-10-team-highlights-friday-visit-watch.md` | 2026-11-10，周五团队拜访对照不放正文查看链 |
| `2026-11-10-visit-recap-card-default-color.md` | 2026-11-10，拜访复盘卡片头使用默认蓝色 |
| `2026-11-10-sales-highlights-key-findings.md` | 2026-11-10，销售今日重点把建议关注改成关键发现 |
| `2026-11-10-sales-immediate-status-null.md` | 2026-11-10，立即处理一对一绑定任务且不回传状态 |
| `2026-11-11-wecom-bot-push.md` | 2026-11-11，企微经 Sia bot 推送个人消息 |
| `2026-11-12-visit-recap-audience.md` | 2026-11-12，拜访复盘谁能打开页面 |
| `2026-11-16-sales-highlights-key-finding-type.md` | 2026-11-16，销售今日重点读取关键发现类型，tab 仍是 open_risks |
| `2026-11-17-ops-demo-cc.md` | 2026-11-17，运维抄送扩展与演示旁路抄送 |
| `2026-11-17-database-dialect.md` | 2026-11-17，TiDB / PostgreSQL 双方言实现（双迁移树与适配） |
| `2026-11-18-cxo-highlights-card-summary.md` | 2026-11-18，CXO 今日重点卡片展示摘要 |
| `2026-11-20-visit-opportunity-review-push.md` | 2026-11-20，本次拜访商机评估推送，默认关闭 |
| `2026-11-20-leader-meeting-review-summary-b64.md` | 2026-11-20，例会复盘卡片解码带前缀的会议总结 |
| `2026-11-24-leader-meeting-cxo-card.md` | 2026-11-24，例会管理评价卡片发给 CXO |
| `2026-11-24-daily-report-billing-on-delivery.md` | 2026-11-24，日报只在真正发出后计费 |
| `2026-11-24-weekly-report-billing-on-delivery.md` | 2026-11-24，周报只在卡片真正发出后计费 |
| `2026-11-25-im-card-layout.md` | 2026-11-25，复盘和今日重点卡片排版 |
| `2026-11-25-minutes-transcript-error.md` | 2026-11-25，妙记文字记录读取失败时提示改用文档链接 |
| `2026-11-27-visit-recap-unified.md` | 2026-11-27，拜访复盘经营复盘优先统一报告 |
| `2026-11-27-visit-related-files.md` | 2026-11-27，拜访记录增加相关文件资料数组 |
| `2026-11-30-wecom-weekly-report-week.md` | 2026-11-30，企微周报查看报告按结束日周序 |
| `2026-11-30-im-push-zones.md` | 2026-11-30，企微卡片分区和钉钉分割线 |
| `2026-12-01-visit-collaborator-cc.md` | 2026-12-01，协同人同时命中抄送规则时按抄送收卡 |
| `2026-12-01-push-latest-platform.md` | 2026-12-01，一人多平台只发最新绑定的平台 |
| `2026-12-01-visit-card-no-local-fallback.md` | 2026-12-01，拜访卡片去掉本地兜底推送，失败后手动重新入队 |
| `2026-12-02-notification-registry-deliveries.md` | 2026-12-02，推送场景登记册、只读管理接口和发送记录 |
| `2026-12-02-notification-pipeline-shadow.md` | 2026-12-02，推送流水线、商机评估影子比对与切换、策略预览、发送记录查询与批次重推 |
| `2026-12-02-notification-group-bindings-visit-cutover.md` | 2026-12-02，部门群绑定表与接口、旧配置写入拦截、客户群/商机群、拜访卡片影子与切换 |
| `2026-12-02-notification-policy-audience-write-apis.md` | 2026-12-02，场景策略与受众版本的保存和生效、另存受众、抄送规则管理与 event_type 改名、拜访推送策略旧配置写入拦截 |
| `2026-12-02-notification-company-scenes-pipeline.md` | 2026-12-02，公司日报/周报/CXO 今日重点/例会管理评价卡接入流水线与发送记录，计费与抄送改为登记册声明，页面权限读生效名单 |
| `2026-12-02-notification-department-personal-pipeline.md` | 2026-12-02，部门日报/周报、销售个人日报、团队今日重点接入流水线与发送记录，新增部门负责人角色与接收权限要求，按人内容只发本人，部门 Markdown 旁路改为登记册声明 |
| `2026-12-02-notification-report-push-policy-retire.md` | 2026-12-02，日报周报推送配置 `report_push_policy` 停写，改开关和名单只走推送场景策略 |
| `2026-12-02-notification-admin-api-freeze.md` | 2026-12-02，推送管理 33 个接口冻结：前端交接文档、测试生成的响应示例与接口快照、接口摘要/权限/错误码，旧版 `GET /notification/preview` 标为废弃 |
| `2026-12-03-notification-review-fixes.md` | 2026-12-03，上线前修复：定时任务路径的切换读取与发送记录在 autocommit 连接上生效，影子出错不影响调用方事务，拜访场景流水线解析出错回退旧路径，流水线模式补发按生效策略，过期发送记录分批清理 |
| `2026-12-03-notification-admin-menu.md` | 2026-12-03，系统管理菜单新增第四部分「推送管理」：默认 menu_config 增加 admin-console-notifications（order 340），父级补推送查看权限，只有推送权限的用户也能进系统管理 |
| `2026-12-04-visit-url-export.md` | 2026-12-04，跟进记录导出增加会议链接或文件 URL |
| `2026-12-04-crm-entity-index-retire.md` | 2026-12-04，停用 CRM 实体和复盘会话的知识图谱、向量库与问答，并收口实体表模型 |
| `2026-12-04-crm-views-remove.md` | 2026-12-04，下线 CRM 列表视图的查询、字段和筛选项接口 |
| `2026-12-04-crm-entity-schema-adapt.md` | 2026-12-04，CRM 实体缩表后，客户、商机、线索和 CRM 用户改读新列 |
| `2026-12-04-review-session-rag-cleanup.md` | 2026-12-04，清理已停用的复盘会话文档构建与问答实现，对外结果不变 |
| `2026-12-09-extract-todo-proposals.md` | 2026-12-09，列表挂 todo_proposal；有则 promote，无则 base-api |
| `2026-12-09-crm-todo-items.md` | 2026-12-09，任务读取、卡片、日报和周指标改查 crm_todo_items |
| `2026-12-09-visit-list-linked-crm.md` | 2026-12-09，拜访列表在关联客户范围打开后与详情对齐 |
| `2026-12-09-ai-backend-oom-list-guards.md` | 2026-12-09，周跟进筛选与复盘列表读路径降内存，缓解 ai-backend OOM |
| `2026-12-09-cxo-report-department-access.md` | 2026-12-09，部门级 CXO 报告按部门 review 查看权限可读 |
| `2026-12-10-todo-company-facts-handoff.md` | 2026-12-10，todo 公司级 facts 移交：默认不写 company facts，推送去副作用 |
| `2026-12-10-todo-rebuild-retire.md` | 2026-12-10，todo rebuild 族任务 skipped，服务默认停写 weekly/assignee facts |
| `2026-12-11-decouple-push-weekly-metrics.md` | 2026-12-11，todo 全部三类统计/周推送任务停 Beat 并返回 skipped，清理死代码 |
| `2026-12-11-visit-legacy-card-remove-tasks.md` | 2026-12-11，拜访 legacy 卡片切新模板，全链路清理 visit_tasks/tasks/task_count 与 visit_task_eval |
| `2026-12-11-bitable-writeback-retire.md` | 2026-12-11，删除 bitable_import 与多维表格相关配置/接口，移除退役 todo 三个任务、路由、配置与管理端入口 |
| `2026-12-14-visit-extract-decision-bind.md` | 2026-12-14，全量四场景 decisions 放开回绑（拜访潜在新商机复用 adopted_todo_id 列仅查商机表，四场景无提案任务回绑 todo ID） |
| `2026-12-15-minutes-artifacts-fallback.md` | 2026-12-15，飞书 / Lark 妙记文字记录缺失时降级调用 `/minutes/v1/minutes/{token}/artifacts` 并追加 `minutes:minutes.artifacts:read` scope |
| `2026-12-15-visit-verify-timeout-and-ark-thinking.md` | 2026-12-15，拜访记录质量评估超时配置化（默认 60s/30s）与剩余预算控制，`call_ark_llm` 增加 `thinking` 开关与耗时/token 观测日志 |
| `2026-12-16-backend-review-fixes.md` | 2026-12-16，后端代码审查一二阶段修复代码落点：管理端 trigger 迁移、评论 `mentioned_user_ids` 与 `FOR UPDATE` 行锁、OAuth 缓存加锁与事件循环解阻、平台超时与非 0 码校验、写回/任务/图谱/对话流 Bug 修复 |
| `2026-12-16-backend-architecture-refactor.md` | 2026-12-16，后端代码审查第三阶段架构收敛代码落点：抽取 `today_highlights_base`、`visit_record_card_resend`、`_crm_scope_common`，收口 `celery.py` crontab、`crm_writeback_service` 策略表与批查、以及 `api_server`/`main` 统一应用工厂 |
| `2026-12-16-backend-hardening-and-perf.md` | 2026-12-16，续聊 `user_can_append_chat` 鉴权、推送去重/原子 Fork/原子建索引抢占/任务超时、`JSON_SEARCH` 转义与多处 N+1/向量列 defer/只写 Excel 内存优化 |
| `2026-12-16-backend-large-files-split.md` | 2026-12-16，拆分 `platform_notification_service.py`、`app/api/routes/notification.py`、`app/api/routes/crm/models.py`、`app/tasks/cron_jobs.py` 为领域子包与兼容门面，保留全部符号、路由与 Celery 任务名 |
| `2026-12-16-sales-highlights-card-layout.md` | 2026-12-16，销售个人今日重点卡片改版代码落点：`sales_card_title` 带星期几、`_primary_card_section` 主卡三态与「查看详情/还有 X 条立即处理」、下线 `next_week_confirm`、`SALES_HIGHLIGHTS_NEXT_WEEK_PLAN_ENABLED` 默认关闭开关、飞书单分割线+灰字底栏与三端渲染 |
| `2026-12-17-sales-weekly-plan.md` | 2026-12-17（2026-12-21 对齐成员摘要），周计划设计与代码落点：11 张 `crm_weekly_plan_*` 表（含提交版本快照、租户节奏配置）、字段 schema 与 `agg_tag` 汇总白名单、双份 Alembic 迁移、Celery 单 tick 调度与幂等键、回款全手填与余额不可加、本期关闭提交后 AI 评估，负责人报告生成成员计划/支持摘要并可查看成员计划详情、正式报告只读发布快照（无最新状态 / delta）、今日重点卡片区块入口；2026-12-21 去掉 token、补充说明、支持需求处理与需求链，报告指标瘦身 |
| `2026-12-18-sales-weekly-plan-frontend.md` | 2026-12-18（2026-12-21 补成员摘要），周计划前端设计与接口对接：`/v2/weekly-plan` 列表 / 表单 / 报告页结构、状态驱动渲染与锁定态、填写/报告/成员详情链接、回款/计划/支持需求交互（不含跨周延续与支持需求处理）、本期不展示提交后 AI 评估、负责人报告展示成员计划/支持摘要、报告只读发布快照、全部接口请求响应示例与错误码、枚举字典与自测清单 |
| `2026-12-22-local-contacts-retire.md` | 2026-12-22，下线本地联系人代码、权限、Aldebaran 联系人入队与配置，双迁移将 `local_contacts` 重命名为 `local_contacts_archive`（保留历史数据，支持回滚重命名） |
| `2026-12-23-leader-cxo-week-execution-footer.md` | 2026-12-23，团队 / CXO 今日重点底栏本周执行代码落点：团队按钮文案与周一过滤、CXO `card_footer_buttons`、飞书灰字底栏、企微横栏「团队本周执行 / 公司本周执行」 |
| `2026-12-23-sales-task-created-title.md` | 2026-12-23，任务创建提醒文案代码落点：`_build_sales_task_created_message` 首行固定「新任务」，版式拆分与入口不变 |
| `2026-12-23-visit-export-page-size.md` | 2026-12-23，导出接口改用 `VisitRecordExportRequest`，`page_size` 上限 10000；查询仍用 `VisitRecordQueryRequest` 上限 500 |
| `2026-12-24-report-text-annotations.md` | 2026-12-24，报告正文划词评论与建任务：`crm_subject_interactions` 加 `anchor`、`mentions` JSON 列、报告适配器、`/crm/report-annotations` 接口与通知 |
| `2026-12-24-report-text-annotations-phase2.md` | 2026-12-24，报告划词评论第二期：`bi_report`、`review_cxo_report`、`weekly_plan_report` 与管理评价适配器，可见判定对照 base-api / 现有读取接口，不加表不加接口 |
| `2026-12-25-sales-next-week-plan-url.md` | 2026-12-25，销售周五个人卡「下周计划」改为 `build_sales_weekly_plan_url(period_key)`，打开 `/v2/weekly-plan/{period_key}` |
| `2026-12-25-visit-record-extra.md` | 2026-12-25，拜访记录表增加可空 JSON 列 extra，创建和查询读写自定义扩展字段 |
| `2026-12-25-bot-name.md` | 2026-12-25，BOT_NAME 与 bot_brand 渲染身份提示、问答提示词、站点默认描述、拜访备注前缀和系统用户展示名 |
| `2026-12-28-weekly-plan-push-retry-limit.md` | 2026-12-28，周计划推送与提醒最多 3 次，失败后按 `PUSH_RETRY_INTERVAL_MINUTES` 间隔再试 |
| `2026-12-28-zhiketong-visit-writeback.md` | 2026-12-28，拜访回写增加 `ZHIKETONG`，批量 POST `/crm-http-api/zhiketong/visit-record/batch`，每批最多 20 条 |
| `2026-12-28-cxo-monday-last-week-trend.md` | 2026-12-28，CXO 周一卡第一块读取 `crm_review_cxo_report`：`report_level=company`，`period` 为上个周日所在 ISO 周，链接 `/v2/business/weekly-insight?sessionId=&agent=insight` |
| `2026-12-28-sales-highlights-weekly-plan-entry.md` | 2026-12-28，销售个人卡三端去掉 `weekly_plan_block` 渲染，`next_week_plan_link` 随 `SALES_WEEKLY_PLAN_ENABLED` 与开窗态自动展示并优先取 `weekly_plan_period_key` |
| `2026-12-29-cxo-weekly-plan-report-no-member-plans.md` | 2026-12-29，在 `build_report_data`、`render_markdown`、`build_team_facts` 与 `get_report_detail` 新增四项金额逐级汇总（`received_sum / unbilled_sum / outstanding_sum / overdue_sum`），并将 CXO 报告统一收敛为团队粒度并兼容历史快照 |
| `2026-12-29-weekly-followup-replay-visit-nodes.md` | 2026-12-29，周跟进只读 `crm_deal_replay_nodes` 中落在自身周界内的 `VISIT` 节点，开关 `CRM_WEEKLY_FOLLOWUP_REPLAY_ENABLED` 默认关闭；不读 `WEEKLY_REVIEW`；claims 全覆盖时合并诊断与延续风险，其余注入实体/rollup prompt |
