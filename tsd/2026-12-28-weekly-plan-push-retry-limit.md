# 技术规格说明书：周计划推送最多尝试三次并拉开间隔

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-28 |
| 变更窗口 | 2026-12-28 |
| 前置说明书 | `tsd/2026-12-17-sales-weekly-plan.md` |
| 对应 FSD | `fsd/2026-12-28-weekly-plan-push-retry-limit.md` |
| 关联服务 | backend |
| 关联功能模块 | crm/weekly_plan、notification |

用户可见行为见对应 FSD。没有新表、迁移或接口。

## 1. 代码落点

`SALES_WEEKLY_PLAN_PUSH_MAX_ATTEMPTS` 与 `SALES_WEEKLY_PLAN_REMIND_MAX_ATTEMPTS` 默认值改为 `3`。新增 `SALES_WEEKLY_PLAN_PUSH_RETRY_INTERVAL_MINUTES`，默认 `30`。

`claim_task` 增加可选 `min_retry_interval`。失败记录未满该间隔时返回 `skipped`，不增加 `attempt`；超时 `running` 的回收也同时受 running 超时与最小重试间隔约束，取两者较长时间。`run_preview_push`、`run_report_push`、`run_remind` 传入该间隔；报告生成、开窗、锁定仍按原逻辑，不受推送间隔约束。

`task_claim_action` 统一状态、次数、running 超时和重试间隔判断，`can_dispatch_task` 供 tick 预检。worker 内已有任务记录的重试 / 回收使用带原 `status + attempt` 条件的原子更新，只有更新成功的 worker 返回 `run`，避免并发 worker 同时通过判断造成重复推送或次数失真；首次插入仍由 `idem_key` 唯一约束保护。`finish_task` 同样仅允许当前 `running + attempt` 条件更新，超时旧 worker 的完成结果不会覆盖已回收的新尝试。最后一次 `running` 超时且次数已耗尽时，`settle_exhausted_running_task` 会在窗口内原子落为 `expired`，不再等窗口结束。

tick 仍按原窗口派发：提醒不超过 `lock_at`，预览和正式推送不超过各自计划时间后 24 小时。窗口内若未满间隔、正在运行、已成功，或已尝试 3 次且仍失败，后续 tick 不再派发空任务。预览 / 正式推送先按各自 `idem_key` 预检，再查询对应类型、范围的报告是否已发布，未发布时不派发 `waiting` 空任务。周期级提醒任务预检前仍执行原名单同步，避免漏掉窗口内新增组架成员，随后只在至少一名未提交应填人的提醒可运行时派发；名单同步异常时 rollback、记录日志并允许独立提醒 worker 尝试，不能中断后续报告生成与推送步骤。

preview / formal 报告尚未发布时，推送任务在 `claim_task` 前返回 `waiting / report_not_ready`，不写任务日志、不消耗推送尝试次数。报告发布后第一次真实推送记为 `attempt=1`。接收人目录或平台解析异常同样在 claim 前返回 `waiting / recipient_resolution_failed`，不计次数；解析成功但确实无负责人 / CXO 接收人、全部退订及实际 IM 发送失败仍按失败尝试计数。配置修复仅在次数尚未耗尽时可在窗口内补试，第 3 次失败后即使窗口未结束也不再补推。

## 2. 这次不改

- 报告生成失败仍最多尝试 3 次，失败后下一轮 tick 仍可立即重跑。
- 已成功接收人跳过、发送记录写入 `notification_deliveries` 的方式不变。
- 窗口外 `failed` / 超时 `running` 的过期清理仍保留。

## 3. 上线数据修复

旧版本会把 `preview 报告尚未生成` / `正式报告尚未生成` 写成失败任务并增加 `attempt`。上线新三次上限前，必须按受影响周期执行以下命令，先 dry-run 核对，再加 `--apply`：

```bash
python scripts/repair_weekly_plan_data.py \
  --action reset-report-waiting-pushes \
  --period-key 2026-W51 \
  --reason "上线前清理历史报告等待记录"
```

该动作只删除 `preview_push / report_push` 中两类精确错误且未成功的记录，并写入 JSONL 审计日志；真实 IM 失败、提醒、报告生成及成功推送记录不受影响。删除后首次真实发送重新生成 `attempt=1`，避免历史等待记录卡死后续推送。

## 4. 测试

`backend/tests/test_crm_weekly_plan.py` 覆盖：三次上限与 30 分钟间隔；并发抢占与旧 worker 完成结果隔离；最后一次 `running` 超时落终态；报告未就绪及接收人解析异常不消耗次数；报告发布和重试到点后才由 tick 派发；提醒预检异常不中断后续步骤，且仍同步窗口内新增组架成员；修复脚本 dry-run 不误删、apply 只清理两类历史等待记录。原有成功重试与部分失败补发用例改为等到间隔之后再断言。
