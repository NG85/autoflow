# 功能规格说明书：拜访卡片去掉本地兜底推送，失败后手动重新入队

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-01 |
| 变更窗口 | 2026-12-01 |
| 前置说明书 | `fsd/2026-10-10-autoflow-baseline.md` |
| 关联服务 | backend；Aldebaran；OAuth |
| 关联功能模块 | notification、visit_record |
| 前端接入 | 新接口 `POST /notification/visit-records/{record_id}/requeue`，前端联调在后续阶段统一进行 |

历史说明书不改。

## 1. 这次做什么

拜访记录保存或修订后，卡片只经 Aldebaran 处理后回调推送。去掉本服务的本地兜底推卡，也去掉控制它的开关 `ALDEBARAN_VISIT_RECORD_POST_PROCESS_ENABLED`。上线前已核实各集群都没有关闭这个开关，部署无需调整。

通知 Aldebaran 入队失败时：

- 卡片推送状态置为 `failed`，修订记录的卡片状态同样置为 `failed`。之前会停在「处理中」或改走本地推一张没有任务列表的卡。
- 不新增失败原因字段。日志以 `VISIT_CARD_ENQUEUE_FAILED` 开头，写明记录 ID、修订序号、消息类型和 Aldebaran 返回的错误。
- 不加定时扫描，补推只走手动重新入队。

新增手动重新入队：

- 接口：`POST /notification/visit-records/{record_id}/requeue`，需要 `notification:deliveries:retry` 权限。
- 只接受卡片状态为 `failed` 的记录，不区分入队失败还是推送失败。记录不存在返回 404，状态不是 `failed` 返回 409。
- 最新一次修订的卡片也是 `failed` 时，按修订事件重新入队；否则按保存事件重新入队。
- 入队成功后卡片状态改为 `awaiting_callback`，由 Aldebaran 回调重新推卡。推送失败的记录会整条重走，所有收件人重新收卡，回调后可能再计费一次。
- 再次入队失败返回 502，状态仍为 `failed`。

## 2. 验收

- Aldebaran 不可用时保存拜访记录：卡片状态为 `failed`，没有收到本地兜底卡，日志能用 `VISIT_CARD_ENQUEUE_FAILED` 搜到这条记录。
- 对这条记录调用重新入队：返回成功，状态变为 `awaiting_callback`，Aldebaran 回调后收件人收到卡片。
- 对已推送或等待回调的记录调用重新入队：返回 409，不通知 Aldebaran。
- 没有 `notification:deliveries:retry` 权限的用户调用：返回 403。
- Aldebaran 正常时，保存和修订后的推卡流程与之前一致。
