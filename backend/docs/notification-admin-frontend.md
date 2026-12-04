# 推送管理：前端接入

推送管理后台的接口已冻结，前端在 ask-anything-fe 里接。本文按页面列接口，每个接口给出用途、权限和错误码，请求和响应看示例快照。

| 文件 | 内容 |
| --- | --- |
| `backend/docs/notification-admin-api/examples.json` | 每个接口的真实请求和响应，由测试从接口调用生成。本文用 `示例：xxx` 指向其中的键 |
| `backend/docs/notification-admin-api/openapi.json` | 路径、查询参数、请求体模型、摘要、所需权限（`x-permission`）和错误码 |

快照和接口由测试 `tests/test_notification_admin_api_examples.py` 互相校验：接口行为一变，测试就失败。冻结以后改接口，要先和前端对齐，再用 `UPDATE_NOTIFICATION_API_EXAMPLES=1` 重写快照，并在 MR 里附上快照 diff。

`POST /notification/push` 是业务方触发推送的入口，不属于管理后台，不在本文范围内。

---

## 1. 通用约定

接口前缀是 `/api/v1/notification`，下文省略。登录态沿用现有接口。

成功时返回：

```json
{"code": 0, "message": "ok", "data": ...}
```

失败时没有 `code`，只有 HTTP 状态码和 `detail`。`detail` 有三种形状，前端按类型分支处理：

| 形状 | 出现在 | 示例 |
| --- | --- | --- |
| 字符串 | 大多数 403、404，以及抄送规则、群绑定的 422 | `errors.forbidden`、`errors.unknown_scene` |
| 对象，带 `reason` | 409 冲突。按 `reason` 决定提示和下一步 | `errors.version_conflict`、`errors.access_change_unconfirmed` |
| 对象，带 `errors` | 策略、受众或草稿校验失败的 422。`errors[].path` 指向出错字段，可以标到表单上 | `errors.invalid_policy` |
| 数组 | 请求体或参数格式不对，由框架返回的 422。`detail[].loc` 指向字段 | `errors.request_validation` |

示例里的时间统一写成 `2026-12-02T08:00:00`；测试库里随机生成的 UUID 换成 `00000000-0000-4000-8000-00000000000N`，同一个 id 在文件里对应同一个编号。超过 3 项的响应列表只留前 2 项，最后一项写成 `"…另 N 项"`。真实响应没有这些替换。

### 权限

页面入口和按钮按下表的功能权限控制。没有权限时接口返回 403，`detail` 是中文说明。

| 权限码 | 能做什么 |
| --- | --- |
| `notification:scenes:view` | 看场景、版本、受众、抄送规则、群绑定、客户群 |
| `notification:scenes:preview` | 预览接收人 |
| `notification:deliveries:view` | 看发送记录和影子差异 |
| `notification:deliveries:retry` | 重推失败批次、拜访卡片重新入队 |
| `notification:policy:edit` | 保存和生效策略版本、改切换模式、管受众、抄送规则、群绑定 |

「我的推送订阅」两个接口不要求功能权限，任何登录用户都能调，只能改自己的订阅。

---

## 2. 场景列表与详情

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /scenes` | 所有场景，带变体开关、生效策略来源和版本、引用的受众 | scenes:view | 403 | `scenes.list` |
| `GET /scenes/{scene}` | 单个场景：策略内容、受众内容、可编辑的目标类型和策略 JSON Schema | scenes:view | 403、404 未知场景 | `scenes.detail`、`scenes.detail_department` |
| `GET /target-kinds` | 受众目标类型目录，用来画「添加目标」下拉 | scenes:view | 403 | `target_kinds.list` |

字段说明：

- `active_policy.source` 为 `legacy` 表示还没发布过版本，用的是旧配置编译出来的策略；为 `version` 时看 `active_policy.version`。
- `policy_schema` 和 `target_kinds[].params_schema` 是 JSON Schema，表单可以按它生成。`target_kinds[].editable` 为 `false` 的类型只展示不让加。
- `used_for_access` 为 `true` 的场景，受众同时决定页面访问权限。改这类场景的受众，生效时要二次确认，见第 4 节。

## 3. 接收人预览

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `POST /preview` | 按生效策略解析接收人，不发送。带 `draft` 时同时返回草稿结果和差异 | scenes:preview | 403；404 未知场景、拜访记录或用户不存在；422 场景不支持预览、缺上下文字段或草稿不合法 | `preview.visit`、`preview.visit_draft`、`preview.company`、`preview.department`、`preview.personal` |
| `GET /preview` | 旧版预览，**已废弃**，不要再接 | scenes:preview | 403 | `preview.legacy_get` |

`context` 里要填哪个字段由场景决定，看场景详情里的 `requires_record_id`、`requires_department` 和 `context_type`：

| 场景类型 | `context` |
| --- | --- |
| 拜访类（`context_type` 为 `visit`） | `record_id` |
| 部门日报、周报 | `department_name` 或 `department_id`，二选一 |
| 按人生成内容（个人日报、团队今日重点等） | `user_id`：内容主人的本地用户 id |
| 公司级 | 不用填；`recipient_user_ids` 只用于收窄 |

响应里 `will_send` 是会收到的人，`groups` 是会收到的群。`suppressed`、`opted_out`、`quota_insufficient`、`unavailable_targets` 分别是被规则去掉、本人退订、额度不够、目标解析不到的。带 `draft` 时，顶层是草稿结果，`active` 是生效结果，`diff[].status` 是中文的增减标记。

## 4. 策略版本与切换

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /scenes/{scene}/versions` | 版本历史和当前生效版本 | scenes:view | 403、404 | `versions.list_empty`、`versions.list` |
| `POST /scenes/{scene}/versions` | 保存草稿版本，不生效；返回样本差异 | policy:edit | 403、404、409 `version_conflict`、422 策略不合法 | `versions.create` |
| `POST /scenes/{scene}/versions/{version}/activate` | 生效某个版本，回滚也用它 | policy:edit | 403、404、409 `active_version_conflict` 或 `access_change_unconfirmed` | `versions.activate` |
| `POST /scenes/{scene}/fork-audience` | 场景当前引用共享受众时，复制一份专用受众并生效引用它的版本，名单不变 | policy:edit | 403、404、409 `version_conflict` 或 `audience_exists`、422 | `scenes.fork_audience` |
| `GET /scenes/{scene}/cutover` | 当前切换模式和影子运行统计 | scenes:view | 403、404 | `cutover.get` |
| `PUT /scenes/{scene}/cutover` | 设置模式：`legacy`、`shadow`、`pipeline` | policy:edit | 403、404、422 场景未接入流水线或 mode 非法 | `cutover.update`、`errors.cutover_unsupported` |

并发控制：

- 保存版本时带 `expected_version`：页面打开时看到的最新版本号，没有版本时传 `0`。别人先保存了，会返回 409 `version_conflict` 和 `latest_version`，提示刷新后重做。
- 生效时带 `expected_active_version`：页面打开时的生效版本号，没有时传 `0`。冲突返回 409 `active_version_conflict` 和 `active_version`。
- 保存结果里 `access_change.required` 为 `true` 时，生效会返回 409 `access_change_unconfirmed`，`scenes` 是受影响的授权场景。弹窗确认后带 `confirm_access_change: true` 重新提交。

保存结果里 `diff` 是在样本上算出的接收人差异。拜访类场景可以用 `sample_record_ids` 指定样本，不填时取最近 `sample_size` 条拜访；公司、部门、按人场景由后端自己选样本。`diff.supported` 为 `false` 时该场景还不能预览，不展示差异。

`cutover.shadow` 里的 `diff_runs`、`recent_diff_rows` 用来判断能不能切到 `pipeline`：影子期间差异为 0 再切。

## 5. 受众

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /audiences` | 受众列表 | scenes:view | 403 | `audiences.list` |
| `GET /audiences/{audience_id}` | 受众内容、版本历史、引用它的场景 | scenes:view | 403、404 | `audiences.detail` |
| `POST /audiences` | 新建受众：给 `body`，或用 `copy_from` 复制已有受众的生效版本 | policy:edit | 403、404 `copy_from` 不存在、409 `audience_exists`、422 | `audiences.create`、`errors.audience_exists` |
| `POST /audiences/{audience_id}/versions` | 保存受众草稿版本，返回每个引用场景的样本差异 | policy:edit | 403、404、409 `version_conflict`、422 | `audiences.version_create`、`audiences.version_create_access` |
| `POST /audiences/{audience_id}/versions/{version}/activate` | 生效或回滚受众版本，引用它的场景一起变 | policy:edit | 403、404、409 `active_version_conflict` 或 `access_change_unconfirmed` | `audiences.version_activate`、`errors.access_change_unconfirmed` |

受众被多个场景共用时，改一次影响所有引用场景。只想改一个场景，先调 `fork-audience`。`audience_id` 只能用小写字母、数字和下划线。

## 6. 抄送规则

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /cc-rules` | 规则列表，可按 `scene`、`scope_type`、`enabled` 过滤 | scenes:view | 403 | `cc_rules.list` |
| `GET /cc-rules/match` | 某个录入人命中哪些规则，合并后抄送给谁 | scenes:view | 403、422 | `cc_rules.match` |
| `POST /cc-rules` | 新建规则 | policy:edit | 403、422 | `cc_rules.create` |
| `PATCH /cc-rules/{rule_id}` | 改规则，只传要改的字段 | policy:edit | 403、404、422 | `cc_rules.update` |
| `DELETE /cc-rules/{rule_id}` | 删除规则 | policy:edit | 403、404 | `cc_rules.delete` |

`scope_type` 为 `user` 时必须给 `scope_user_id`（录入人），为 `department` 时必须给 `scope_department_id`。写操作的响应里有 `impact`：影响的场景和接收人增减，保存后展示给操作人。

## 7. 群绑定与客户群

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /group-bindings` | 部门群绑定列表 | scenes:view | 403 | `group_bindings.list` |
| `POST /group-bindings` | 新建绑定 | policy:edit | 403、422 | `group_bindings.create` |
| `PATCH /group-bindings/{binding_id}` | 改绑定，只传要改的字段 | policy:edit | 403、404、422 | `group_bindings.update` |
| `DELETE /group-bindings/{binding_id}` | 删除绑定 | policy:edit | 403、404 | `group_bindings.delete` |
| `GET /entity-groups` | 客户群、商机群，只读 | scenes:view | 403 | `entity_groups.list` |

写操作的响应里 `impact.added`、`impact.removed` 是因此多收或少收的场景。客户群、商机群来自飞书客户群同步，这里不能改。

## 8. 发送记录、重推与影子差异

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /deliveries` | 发送记录，可按场景、实体、接收人、批次、状态、时间过滤，分页 | deliveries:view | 403 | `deliveries.list` |
| `GET /deliveries/batches/{batch_id}` | 一批推送的全部记录、状态统计和影子差异 | deliveries:view | 403、404 | `deliveries.batch` |
| `POST /deliveries/batches/{batch_id}/retry` | 只重推本批次可重试的失败个人；不重推群，不重新解析策略，不计费 | deliveries:retry | 403、404、409 `scene_not_supported` 或 `payload_missing` | `deliveries.retry`、`errors.batch_not_found` |
| `GET /shadow-diffs` | 影子模式下新旧路径的差异记录 | deliveries:view | 403 | `shadow_diffs.list` |
| `POST /visit-records/{record_id}/requeue` | 拜访卡片状态为 `failed` 时重新入队，由回调重新推卡；可能再计费一次 | deliveries:retry | 403、404 记录不存在、409 状态不是 `failed`、502 通知 Aldebaran 失败 | `visit_records.requeue`、`visit_records.requeue_not_failed`、`visit_records.requeue_not_found` |

`start`、`end` 是 UTC 时间，`end` 不含。`status` 取 `sent`、`failed`、`skipped`。批次详情里 `retryable_count` 为 0 或 `has_payload` 为 `false` 时，不要显示重推按钮。

## 9. 我的推送订阅

| 接口 | 用途 | 权限 | 错误 | 示例 |
| --- | --- | --- | --- | --- |
| `GET /preferences` | 当前用户能收、能退订的推送，以及是否已退订 | 无 | — | `preferences.list` |
| `PUT /preferences` | 退订或恢复一项 | 无 | 403 场景不允许退订，或当前用户不在可收范围 | `preferences.update` |

部门日报、周报按部门退订：列表里每个负责的部门一行，提交时带上那一行的 `department_id`。团队今日重点按人退订：列表里只有一行，`department_id` 为空字符串，提交时原样带回。

## 10. 错误示例索引

| 示例 | 状态码 | 说明 |
| --- | --- | --- |
| `errors.forbidden` | 403 | 没有功能权限 |
| `errors.unknown_scene` | 404 | 场景不存在 |
| `errors.request_validation` | 422 | 框架的请求体校验，`detail` 是数组 |
| `errors.invalid_policy` | 422 | 策略校验，`detail.errors[].path` 指向字段 |
| `errors.version_conflict` | 409 | 别人先保存了新版本 |
| `errors.active_version_conflict` | 409 | 别人先改了生效版本 |
| `errors.audience_exists` | 409 | 受众 id 已存在 |
| `errors.access_change_unconfirmed` | 409 | 改动影响页面授权，需要确认 |
| `errors.cutover_unsupported` | 422 | 场景还没接入流水线 |
| `errors.batch_not_found` | 404 | 批次不存在 |
