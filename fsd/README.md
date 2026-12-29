# 功能规格说明书（FSD）

本目录存放 Autoflow backend 的功能规格说明书。说明书由 AI 根据代码或需求生成，由本仓库负责人维护。

## 必要要素

每份文档开头写明：

| 要素 | 内容 |
| --- | --- |
| 作者 | 负责该功能的研发 |
| 时间 | 文档生成日期 |
| 关联服务 | 本仓库的 `backend`、`core`，以及这次改动依赖的外部服务 |
| 关联功能模块 | 对应代码模块，例如 `crm/visit_records` |

功能规格写行为、角色、输入输出和验收。实现落点写在 `tsd/`。

## 怎么追加

已提交的说明书不再修改。功能增加或迭代时，新增一份 FSD，在新文档里指向上一份。

文件名带日期和范围，例如 `2026-10-19-release.md`。

新功能发版时，当次上线的 change list 里至少包含一份新的 FSD。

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
| `2026-11-12-cxo-today-highlights.md` | 2026-11-12，CXO 今日重点推送 |
| `2026-11-12-visit-recap-audience.md` | 2026-11-12，拜访复盘谁能打开页面 |
| `2026-11-16-sales-highlights-key-finding-type.md` | 2026-11-16，销售今日重点读取关键发现类型，tab 仍是 open_risks |
| `2026-11-17-ops-demo-cc.md` | 2026-11-17，运维抄送扩展与演示旁路抄送 |
| `2026-11-17-database-dialect.md` | 2026-11-17，TiDB / PostgreSQL 双方言运行（单环境单方言） |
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
| `2026-12-09-extract-todo-proposals.md` | 2026-12-09，列表带 todo_proposal；有则 promote，无则 base-api |
| `2026-12-09-crm-todo-items.md` | 2026-12-09，任务读取、卡片、日报和周指标改查 crm_todo_items |
| `2026-12-09-visit-list-linked-crm.md` | 2026-12-09，拜访列表在关联客户范围打开后与详情对齐 |
| `2026-12-09-ai-backend-oom-list-guards.md` | 2026-12-09，周跟进筛选与复盘列表读路径降内存，缓解 ai-backend OOM |
| `2026-12-09-cxo-report-department-access.md` | 2026-12-09，部门级 CXO 报告按部门 review 查看权限可读 |
| `2026-12-10-todo-company-facts-handoff.md` | 2026-12-10，todo 公司级 facts 改由 metrics-export 固化，推送不再附带写指标 |
| `2026-12-10-todo-rebuild-retire.md` | 2026-12-10，todo rebuild 族定时固化退役，推送族 weekly 保留 |
| `2026-12-11-decouple-push-weekly-metrics.md` | 2026-12-11，todo 统计与销售任务周推送定时任务全部下线，统计固化全面迁至 metrics-export |
| `2026-12-11-visit-legacy-card-remove-tasks.md` | 2026-12-11，拜访推送 legacy 卡片移除任务进展并切换新模板 |
| `2026-12-11-bitable-writeback-retire.md` | 2026-12-11，多维表格拜访回写整体下线，已退役的 todo 三个任务及其管理端入口彻底移除 |
| `2026-12-14-visit-extract-decision-bind.md` | 2026-12-14，全量抽取场景 decisions 放开回绑：拜访潜在新商机回绑商机 ID（仅查商机表），四场景无提案任务均经 decisions 回绑 todo ID |
| `2026-12-15-minutes-artifacts-fallback.md` | 2026-12-15，飞书 / Lark 妙记未读到文字记录时降级读取妙记 AI 产物（智能纪要等） |
| `2026-12-15-visit-verify-timeout-and-ark-thinking.md` | 2026-12-15，拜访记录质量评估超时放宽至 60s/30s 并可配置，新增 LLM 深度思考（thinking）环境开关 |
| `2026-12-16-backend-review-fixes.md` | 2026-12-16，后端代码审查一二阶段修复：周跟进 trigger 迁入管理端超管鉴权、周跟进评论恢复鉴权并支持被提及人回复、移除硬编码 ARK_API_KEY、修复布尔提权与推送失败漏报、补齐平台超时与并发/稳定性修复 |
| `2026-12-16-backend-architecture-refactor.md` | 2026-12-16，后端代码审查第三阶段架构收敛与去重：今日重点/CRM scope/Celery/回写分发与双应用入口统一，对外业务行为不变 |
| `2026-12-16-backend-hardening-and-perf.md` | 2026-12-16，后端续聊归属鉴权、推送去重与受众 Fork 原子性、Alembic 软链接与任务超时加固及高频 N+1/内存优化 |
| `2026-12-16-backend-large-files-split.md` | 2026-12-16，后端首批大文件模块化拆分（跨平台推送服务、通知管理路由、CRM 路由模型、CRM 定时任务），保留兼容门面且对外行为不变 |
| `2026-12-16-sales-highlights-card-layout.md` | 2026-12-16，销售个人今日重点卡片改版：标题带星期几，主卡三态（立即处理/今日关注/暂无重点事项）且仅展 1 条，去掉关键发现蓝链并下线「下周待确认」，周五「下周行动/下周计划」默认由环境变量开关关闭，底栏每日统一展示「本周执行情况」（任务/拜访/例会） |
| `2026-12-17-sales-weekly-plan.md` | 2026-12-17（2026-12-21 对齐成员摘要并收敛范围），销售周计划填报与周度经营报告：周期窗口与三键定义、三模块表单（本周回款 / 下周计划 / 支持需求）、今日重点卡片区块入口（不新增独立推送，链接不带 token）、锁定后整表只读、报告只看谁填谁没填 + 回款原始数 + 支持需求清单（经营指标与支持需求处理后置，后者由 Aldebaran 接入）、本期不做提交后 AI 评估，负责人报告保留成员计划/支持摘要并可查看成员计划详情、负责人版与 CXO 版报告、模板可配边界与验收分期 |
| `2026-12-22-local-contacts-retire.md` | 2026-12-22，下线本地联系人接口与 `local.contact.saved` 入队，`local_contacts` 表归档重命名为 `local_contacts_archive` |
| `2026-12-23-leader-cxo-week-execution-footer.md` | 2026-12-23，团队和 CXO 今日重点底栏改为「团队本周执行 / 公司本周执行」，每天展示任务、拜访、例会 |
| `2026-12-23-sales-task-created-title.md` | 2026-12-23，任务创建提醒标题改为「新任务」，原创建说明移到正文首行 |
| `2026-12-23-visit-export-page-size.md` | 2026-12-23，跟进记录导出重新接受最多 10000 条，列表分页上限仍为 500 |
| `2026-12-24-report-text-annotations.md` | 2026-12-24，报告正文划词评论与建任务：第一期团队 / CXO 今日重点和拜访复盘，列表展示并带原文，位置只记录不回显，@ 不卡报告权限，各报告默认接收人 |
| `2026-12-24-report-text-annotations-phase2.md` | 2026-12-24，报告划词评论第二期：例会复盘、例会管理评价、review session 报告、周计划报告的可见范围、默认接收人和通知按钮，周计划预览版与正式版分开 |
| `2026-12-25-sales-next-week-plan-url.md` | 2026-12-25，销售周五个人今日重点「下周计划」打开 `/v2/weekly-plan/{period_key}`，例如 `/v2/weekly-plan/2026-W52` |
| `2026-12-25-visit-record-extra.md` | 2026-12-25，拜访记录增加自定义扩展字段 extra |
| `2026-12-25-bot-name.md` | 2026-12-25，机器人显示名可由 BOT_NAME 配置，默认仍为 Sia |
| `2026-12-28-weekly-plan-push-retry-limit.md` | 2026-12-28，周计划填写提醒、预览推送和正式报告推送失败后最多尝试 3 次，两次之间至少间隔 30 分钟 |
| `2026-12-28-zhiketong-visit-writeback.md` | 2026-12-28，拜访记录回写增加直客通模式，按批量接口提交客户拜访 |
| `2026-12-28-cxo-monday-last-week-trend.md` | 2026-12-28，CXO 周一今日重点第一块增加「上周经营趋势」：取上个周日所在 ISO 周的公司级周报，展示摘要并打开 `/v2/business/weekly-insight?sessionId=&agent=insight` |
| `2026-12-28-sales-highlights-weekly-plan-entry.md` | 2026-12-28，销售个人今日重点移除重复「填写下周计划」区块，周计划开启后的开窗期自动展示唯一「下周计划」入口并指向当前开窗周期 |
| `2026-12-29-cxo-weekly-plan-report-no-member-plans.md` | 2026-12-29，周计划四项回款金额统一按「成员 → 部门 → 公司」加和汇总；CXO 正式报告全程收敛到团队粒度（不钻到个人，含历史快照），负责人报告保持完整成员明细 |
| `2026-12-29-weekly-followup-replay-visit-nodes.md` | 2026-12-29，周跟进总结在声明台账之外按自身周界接入 Replay 拜访节点，默认关闭；不读取周度 Review；商机与客户明细可引用本周拜访诊断和延续风险，部门/公司汇总增加高风险或停滞名单 |
