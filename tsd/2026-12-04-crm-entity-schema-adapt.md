# 技术规格说明书：适配 CRM 实体缩表字段

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-04 |
| 变更窗口 | 2026-12-04 |
| 前置说明书 | `tsd/2026-12-04-crm-entity-index-retire.md` |
| 对应 FSD | `fsd/2026-12-04-crm-entity-schema-adapt.md` |
| 关联服务 | backend |
| 关联功能模块 | crm |

用户可见行为见对应 FSD。没有新表、迁移或权限。物理缩表由外部服务完成，本服务只改映射和读取列。

## 1. 代码落点

`CRMAccount`：`person_in_charge` / `person_in_charge_id` / `department` / `delete_flag` 改为 `owner` / `owner_id` / `owner_department_name` / `is_deleted`。读取点在客户仓库、拜访对象权限 SQL、客户商机评估、周报和回写。

`CRMOpportunity`：`customer_id` / `customer_name` 改为 `account_id` / `account_name`，`estimated_tcv` / `estimated_acv` 改为 `DECIMAL(18,2)` 的 `estimated_tcv_amount` / `estimated_acv_amount`，`expected_closing_date` 改为 `DATE` 列 `expected_close_date`。去掉已经删除且本服务不再查询的 `owner_main_department`、`sl_pull_in`、`ppl_product_type`、`general_agent`。复盘无快照时的金额字段默认 `estimated_tcv_amount`，并兼容配置中的旧列名。周报查询和复盘回退详情改为读新列，接口响应键不变。

`CRMLead` 增加 `owner`、`owner_id`。周报优先用 `owner_id`，为空时仍从 `owners` 取第一个负责人。

`CRMUser` 表名改为 `crm_users`，`department` 改为 `department_name`。`EXTERNAL_TABLES` 与回写 SQL 的连接表同步改为 `crm_users`。

## 2. 这次不改

- 不恢复订单、联系人、合同、回款、销售活动模型，也不新增快照表模型。
- 不改复盘快照、周报实体摘要自己的 `expected_closing_date` 列。
- 不改 Aldebaran 返回里的 `amount_field`。
- 不执行 DROP 或数据回填。
