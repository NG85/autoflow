# 技术规格说明书：系统管理新增推送管理入口

| 要素 | 内容 |
| --- | --- |
| 作者 | gaona |
| 时间 | 2026-12-03 |
| 变更窗口 | 2026-12-03 |
| 前置说明书 | `tsd/2026-12-03-notification-review-fixes.md` |
| 对应 FSD | `fsd/2026-12-03-notification-admin-menu.md` |
| 关联服务 | backend |
| 关联功能模块 | notification、menu_config |

用户可见行为见对应 FSD。没有新表、新迁移、新接口、新权限码。

## 1. 代码落点

| 职责 | 位置 |
| --- | --- |
| 默认菜单 | `app/site_settings/default_settings.yml` 的 `menu_config`：新增 `admin-console-notifications`（order 340，icon `Bell`，parent `admin-console`，route `/v2/admin-console/notifications`，audience allowlist 为 `notification:scenes:view`、`notification:deliveries:view`）；父项 `admin-console` 的 `permissions_any` 补这两个权限，否则只有推送权限的用户看不到父菜单 |
| 校验 | `validate_menu_config` 已验证新配置可通过（key 不重复、parent 存在） |
| 前端 | ask-anything-fe 分支 `feat/notification-admin`：`sidebar-config.tsx` 注册 `Bell` 图标，系统管理权限判定纳入两个 view 权限 |

`SiteSetting.get_setting("menu_config")` 数据库有值时用数据库值：已查 UAT（aptsell）`site_settings` 无 `menu_config` 行，走默认配置，部署即生效。

## 2. 这次不改

- 不改菜单下发接口和过滤逻辑。
- 不给已存 `menu_config` 的租户写数据库；这类租户由运维在设置里补菜单项。
