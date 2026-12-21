import logging
from typing import List, Dict, Any, Iterable, Optional


from uuid import UUID


from sqlmodel import Session
from app.models.user_oauth_account import (
    oauth_push_receive_id,
    select_latest_oauth_account,
)
from app.platforms.constants import (
    PLATFORM_DINGTALK,
    PLATFORM_FEISHU,
    PLATFORM_LARK,
    PLATFORM_WECOM,
)
from app.services.oauth_service import oauth_client
from app.services.visit_record_push_recipients import (
    log_skip_inactive_visit_recipient,
)
from app.services.notification_recipient_identity import collapse_to_latest_platform
from app.platforms.notification_types import (
    PERM_DAILY_REPORT_COMPANY_RECEIVE,
    PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    PERM_WEEKLY_REPORT_COMPANY_RECEIVE,
)

logger = logging.getLogger("app.services.platform_notification_service")


from app.services.platform_notification._compat import pns_module
from app.services.platform_notification.helpers import (
    _COMPANY_PERMISSION_RECIPIENT,
)


class NotificationRecipientsMixin:
    def _get_reporting_chain_leaders(
        self,
        base_user_id: str,
        max_levels: int = 1,
        include_leader_identity: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        调用 OAuth 服务查询用户的汇报链，并返回精简后的领导信息列表。

        max_levels=1（拜访卡片等场景）：优先主部门 leader；主部门无 leader 时
        OAuth 会 fallback 到上级部门主管（仅上探一级），不会在有本部门 leader 时再推上级。
        """
        if not base_user_id:
            return []

        return oauth_client.get_reporting_chain_leaders(
            base_user_id=base_user_id,
            max_levels=max_levels,
            include_leader_identity=include_leader_identity,
        )


    def _get_card_permission_receivers(self, permission: str, role_codes: Optional[List[str]] = None) -> List[Dict[str, Any]]:
        """
        调用 OAuth 服务查询具有指定权限和角色代码的用户列表
        
        对应接口：
        POST /permission/users/by-permission
        {
            "permission": permission,
            "roleCodes": role_codes,
            "includeIdentity": true
        }
        """
        return oauth_client.get_users_by_permission(
            permission=permission,
            role_codes=role_codes,
            include_identity=True,
        )


    def _parse_recipient_user_id(self, recipient: Dict[str, Any]) -> Optional[UUID]:
        """从接收者字典解析系统 user_id（兼容 userId / user_id）。"""
        raw = recipient.get("user_id") or recipient.get("userId")
        if not raw:
            return None
        try:
            return UUID(str(raw))
        except (TypeError, ValueError):
            logger.warning(
                "Invalid recipient user_id for receive-permission gate: name=%s raw=%s",
                recipient.get("name"),
                raw,
            )
            return None


    def _user_has_receive_permission(self, user_id: UUID, permission: str) -> bool:
        result = oauth_client.check_function_permission(
            user_id=user_id,
            permission=permission,
        )
        return bool(result.get("function_allowed") or result.get("allowed"))


    def _filter_recipients_by_receive_permission(
        self,
        db_session: Session,
        recipients: Optional[List[Dict[str, Any]]],
        permission: str,
        *,
        report_kind: str,
    ) -> List[Dict[str, Any]]:
        """
        对个人接收者做卡片 receive 资格过滤。
        群推送不走此过滤；无 user_id 的接收者跳过并打日志。
        """
        _ = db_session
        if not recipients:
            return []

        filtered: List[Dict[str, Any]] = []
        for recipient in recipients:
            user_id = self._parse_recipient_user_id(recipient)
            if not user_id:
                logger.warning(
                    "Skip %s recipient without resolvable user_id for permission=%s: name=%s open_id=%s",
                    report_kind,
                    permission,
                    recipient.get("name"),
                    recipient.get("open_id"),
                )
                continue
            if not self._user_has_receive_permission(user_id, permission):
                logger.info(
                    "Skip %s recipient lacking receive permission=%s: name=%s user_id=%s",
                    report_kind,
                    permission,
                    recipient.get("name"),
                    user_id,
                )
                continue
            filtered.append(recipient)
        return filtered


    def get_recipients_for_recorder(
        self, 
        db_session: Session, 
        recorder_name: str = None,
        recorder_id: str = None,
        recorder_profile=None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        获取记录人相关的推送接收者，按平台分组
        包括：记录人本人（多平台绑定时只推 oauth_accounts 中 update_time 较新的 provider）
        + OAuth 汇报链返回的管理层 leader（max_levels=1，含无本部门 leader 时上级 fallback）。
        抄送（notification_cc_rules：user / department / global）由 visit_record_cc_resolver 独立解析。
        返回按平台分组的接收者字典
        """
        recipients_by_platform: Dict[str, List[Dict[str, Any]]] = {}
        
        # 1. 查找记录人的档案（调用方已解析时可传入 recorder_profile，避免重复查询）
        if recorder_profile is None:
            recorder_profile = self._resolve_recorder_profile(
                db_session, recorder_name=recorder_name, recorder_id=recorder_id
            )
        
        if not recorder_profile:
            logger.warning(f"No profile found for recorder: name={recorder_name}, id={recorder_id}")
            return recipients_by_platform
        
        # 2. 获取记录人 OAuth 账号；双绑时只取较新的受支持平台
        oauth_accounts = list(recorder_profile.oauth_users or [])
        if not oauth_accounts:
            logger.warning(
                f"Recorder {recorder_name} (profile: {recorder_profile.name}) has no oauth_user, "
                f"cannot resolve notification recipients via reporting chain"
            )
            return recipients_by_platform
        
        oauth_account = select_latest_oauth_account(oauth_accounts)
        if oauth_account:
            platform = oauth_account.provider
            if platform not in recipients_by_platform:
                recipients_by_platform[platform] = []
            receive_id = oauth_push_receive_id(oauth_account)
            recorder_recipient = {
                "open_id": receive_id,
                "name": recorder_profile.name or recorder_name or "Unknown",
                "type": "recorder",
                "department": recorder_profile.department,
                "receive_id_type": "open_id",
                "platform": platform,
            }
            if recorder_profile.user_id:
                recorder_recipient["user_id"] = str(recorder_profile.user_id)
            recipients_by_platform[platform].append(recorder_recipient)
        else:
            logger.warning(
                "Recorder %s (profile: %s) has no supported oauth_user with receive id, "
                "skipping recorder push",
                recorder_name,
                recorder_profile.name,
            )
        
        # 4. 调用 OAuth 查询管理层 leader（max_levels=1：本部门 leader；无则 fallback 上级部门主管）
        # 使用系统用户ID（user_id），而不是OAuth平台的用户ID
        base_user_id = None
        if recorder_profile.user_id:
            # 将UUID转换为字符串
            base_user_id = str(recorder_profile.user_id)
        else:
            for oauth_account in oauth_accounts:
                if oauth_account.user_id:
                    base_user_id = str(oauth_account.user_id)
                    break
        
        if not base_user_id:
            logger.warning(
                f"Recorder {recorder_name} (profile: {recorder_profile.name}) "
                f"has no system user_id for reporting-chain query"
            )
        else:
            # max_levels=1：有本部门 leader 时仅返回本部门；无 leader 时 OAuth fallback 上级部门主管
            leaders = self._get_reporting_chain_leaders(base_user_id, max_levels=1)
            if not leaders:
                logger.info(
                    f"No leaders found from reporting chain for recorder: "
                    f"name={recorder_name}, id={recorder_id}, base_user_id={base_user_id}"
                )
            else:
                # 5. 将汇报链领导加入接收者列表，仅保留 is_active 的档案
                leader_candidates: List[Dict[str, Any]] = []
                for leader in leaders:
                    platform = leader.get("platform")
                    if not platform:
                        continue

                    if not self._validate_platform_support(platform):
                        logger.warning(f"Leader platform {platform} not supported, skipping")
                        continue

                    open_id = leader.get("open_id")
                    if not open_id:
                        logger.warning(f"Leader missing open_id after normalization: {leader}")
                        continue

                    leader_candidates.append(leader)

                active_leader_open_ids = pns_module().user_profile_repo.get_active_open_ids(
                    db_session,
                    [str(leader["open_id"]) for leader in leader_candidates],
                )
                for leader in leader_candidates:
                    platform = leader["platform"]
                    open_id = leader["open_id"]
                    if str(open_id) not in active_leader_open_ids:
                        log_skip_inactive_visit_recipient(
                            leader, recipient_type="leader"
                        )
                        continue

                    if platform not in recipients_by_platform:
                        recipients_by_platform[platform] = []

                    existing_open_ids = {r["open_id"] for r in recipients_by_platform[platform]}
                    if open_id in existing_open_ids:
                        continue

                    recipients_by_platform[platform].append(
                        {
                            "open_id": open_id,
                            "name": leader.get("name") or "Unknown",
                            "type": "leader",
                            "department": leader.get("department") or "部门团队",
                            "receive_id_type": "open_id",
                            "platform": platform,
                        }
                    )

        return recipients_by_platform


    def get_recipients_for_sales_daily_report(
        self,
        db_session: Session,
        recorder_name: str = None,
        recorder_id: str = None,
        department_name: str = None,
        required_permission: Optional[str] = PERM_DAILY_REPORT_PERSONAL_RECEIVE,
    ) -> List[Dict[str, Any]]:
        """获取销售个人日报推送的接收者 - 只推送给销售本人。required_permission 为空时不查接收权限。"""
        
        recipients = []
        
        # 1. 查找记录人的档案
        recorder_profile = None
        
        if recorder_id:
            # 优先使用recorder_id查找
            recorder_profile = pns_module().user_profile_repo.get_by_recorder_id(db_session, recorder_id)
            if recorder_profile:
                logger.info(f"Found profile by recorder_id: {recorder_id} -> {recorder_profile.name}")
        
        if not recorder_profile and recorder_name:
            # 如果recorder_id没找到，使用姓名和部门组合查找（更精确）
            if department_name:
                recorder_profile = pns_module().user_profile_repo.get_by_name_and_department(
                    db_session, recorder_name, department_name
                )
                if recorder_profile:
                    logger.info(f"Found profile by name+department: {recorder_name} in {department_name} -> {recorder_profile.name}")
            else:
                # 如果没有部门信息，只按姓名查找
                recorder_profile = pns_module().user_profile_repo.get_by_name(db_session, recorder_name)
                if recorder_profile:
                    logger.info(f"Found profile by name only: {recorder_name} -> {recorder_profile.name}")
        
        if not recorder_profile:
            logger.warning(f"No profile found for daily report recipient: name={recorder_name}, id={recorder_id}, department={department_name}")
            # 记录详细信息以便调试
            logger.warning(f"Available profiles with similar names:")
            try:
                all_profiles = pns_module().user_profile_repo.get_all_active_profiles(db_session)
                if recorder_name:
                    similar_names = [p.name for p in all_profiles if recorder_name == p.name]
                    if similar_names:
                        logger.warning(f"Exact name matches found: {similar_names}")
                    else:
                        logger.warning(f"No exact name matches found. Available names: {[p.name for p in all_profiles[:10]]}")
            except Exception as e:
                logger.error(f"Error checking available profiles: {e}")
            return recipients
        
        # 2. 只添加记录人本人（需具备个人日报 receive 权限）
        if not recorder_profile.user_id:
            logger.warning(
                "Recorder %s (profile: %s) has no user_id, cannot gate personal daily report",
                recorder_name,
                recorder_profile.name,
            )
            return recipients

        if required_permission and not self._user_has_receive_permission(
            recorder_profile.user_id,
            required_permission,
        ):
            logger.info(
                "Skip personal daily report: recorder lacks permission=%s name=%s user_id=%s",
                required_permission,
                recorder_profile.name,
                recorder_profile.user_id,
            )
            return recipients

        oauth_account = recorder_profile.oauth_user
        receive_id = oauth_push_receive_id(oauth_account)
        platform = getattr(oauth_account, "provider", None) if oauth_account else None
        if receive_id and platform and self._validate_platform_support(platform):
            recipients.append({
                "open_id": receive_id,
                "name": recorder_profile.name or recorder_name or "Unknown",
                "type": "recorder",
                "department": recorder_profile.department,
                "receive_id_type": "open_id",
                "platform": platform,
                "user_id": str(recorder_profile.user_id),
            })
            logger.info(
                "Found daily report recipient: %s (%s) on %s receive_id=%s",
                recorder_profile.name,
                recorder_profile.department,
                platform,
                receive_id,
            )
        else:
            logger.warning(
                "Recorder %s (profile: %s) has no deliverable push id on %s, cannot send daily report",
                recorder_name,
                recorder_profile.name,
                platform or "unknown",
            )

        return recipients


    def _resolve_recorder_profile(
        self,
        db_session: Session,
        recorder_name: Optional[str],
        recorder_id: Optional[str],
    ):
        recorder_profile = None
        if recorder_id:
            recorder_profile = pns_module().user_profile_repo.get_by_recorder_id(db_session, recorder_id)
        if not recorder_profile and recorder_name:
            recorder_profile = pns_module().user_profile_repo.get_by_name(db_session, recorder_name)
        return recorder_profile


    def get_recipients_for_department_report_from_profile(
        self,
        db_session: Session,
        department_name: str
    ) -> List[Dict[str, Any]]:
        """获取部门日报/周报推送的接收者 - 从profile中获取部门负责人"""
        recipients = []
        
        # 查找部门负责人
        dept_manager = pns_module().user_profile_repo.get_department_manager(
            db_session, department_name
        )
        
        if dept_manager:
            oauth_account = dept_manager.oauth_user
            receive_id = oauth_push_receive_id(oauth_account)
            platform = getattr(oauth_account, "provider", None) if oauth_account else None
            if receive_id and platform and self._validate_platform_support(platform):
                recipient = {
                    "open_id": receive_id,
                    "name": dept_manager.name or dept_manager.direct_manager_name,
                    "type": "department_manager",
                    "department": department_name,
                    "receive_id_type": "open_id",
                    "platform": platform,
                }
                if dept_manager.user_id:
                    recipient["user_id"] = str(dept_manager.user_id)
                recipients.append(recipient)
                logger.info(
                    "Found department manager for %s on %s: %s",
                    department_name,
                    platform,
                    dept_manager.name,
                )
            else:
                logger.warning(
                    "Department manager %s has no deliverable push id on %s",
                    dept_manager.name,
                    platform or "unknown",
                )
        else:
            logger.warning(f"No department manager found for department: {department_name}")
        
        return recipients


    def resolve_department_report_recipients(
        self,
        db_session: Session,
        department_name: str,
        recipients: Optional[List[Dict[str, Any]]] = None,
    ) -> List[Dict[str, Any]]:
        """部门日/周报个人资格：调用方传入优先，否则 OAuth 部门负责人，再回退档案负责人。"""
        if recipients:
            return self._collapse_personal_recipients(db_session, recipients)
        try:
            oauth_map = oauth_client.get_departments_with_leaders() or {}
            oauth_recipients = oauth_map.get(department_name)
            if oauth_recipients:
                return self._collapse_personal_recipients(db_session, oauth_recipients)
        except Exception as exc:
            logger.warning(
                "OAuth departments/leaders failed for %s, fallback to profile: %s",
                department_name,
                exc,
            )
        return self.get_recipients_for_department_report_from_profile(
            db_session, department_name
        )


    def _collapse_personal_recipients(
        self,
        db_session: Session,
        recipients: Iterable[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """一人多平台只发最新绑定的平台。"""
        return collapse_to_latest_platform(
            db_session,
            recipients,
            is_supported=self._validate_platform_support,
        )


    def recipients_from_user_ids(
        self,
        db_session: Session,
        user_ids: List[str],
        *,
        recipient_type: str = "variant_override",
    ) -> List[Dict[str, Any]]:
        """按 user_id 解析可推送个人（覆盖资格集）。"""
        uuids: List[UUID] = []
        seen: set[str] = set()
        ordered: List[str] = []
        for raw in user_ids or []:
            uid = str(raw or "").strip()
            if not uid or uid in seen:
                continue
            seen.add(uid)
            ordered.append(uid)
            try:
                uuids.append(UUID(uid))
            except (TypeError, ValueError):
                continue
        profiles = pns_module().user_profile_repo.get_by_user_ids(db_session, uuids)
        by_uid = {str(p.user_id): p for p in profiles if p.user_id}
        out: List[Dict[str, Any]] = []
        for uid in ordered:
            profile = by_uid.get(uid)
            if not profile:
                continue
            oauth_account = select_latest_oauth_account(list(profile.oauth_users or []))
            receive_id = oauth_push_receive_id(oauth_account)
            if not oauth_account or not receive_id or not oauth_account.provider:
                continue
            if not self._validate_platform_support(oauth_account.provider):
                continue
            out.append(
                {
                    "open_id": receive_id,
                    "name": profile.name or "Unknown",
                    "type": recipient_type,
                    "department": profile.department,
                    "receive_id_type": "open_id",
                    "platform": oauth_account.provider,
                    "user_id": uid,
                    "userId": uid,
                }
            )
        return out


    def get_recipients_for_company_daily_report(self, db_session: Session) -> List[Dict[str, Any]]:
        """
        获取公司日报推送的接收者
        
        规则：
        - 调用 OAuth 权限服务，查询拥有
          permission = notification:daily_report_company:receive
          的用户作为接收人
        """
        return self.company_permission_recipients(db_session, PERM_DAILY_REPORT_COMPANY_RECEIVE)


    def company_permission_recipients(self, db_session: Session, permission: str) -> List[Dict[str, Any]]:
        """公司级报告：持有 permission 的用户，去掉没账号或平台不支持的，同一人只留一个账号。"""
        recipient_type, department = _COMPANY_PERMISSION_RECIPIENT.get(
            permission, ("permission_recipient", None)
        )
        recipients: List[Dict[str, Any]] = []
        for user in self._get_card_permission_receivers(permission=permission):
            platform = user.get("platform")
            open_id = user.get("open_id")
            name = user.get("name") or "Unknown"

            if not platform or not open_id:
                logger.warning(f"Skip {permission} card-permission user without platform/open_id: {user}")
                continue

            if not self._validate_platform_support(platform):
                logger.warning(f"{permission} user platform {platform} not supported, skipping")
                continue

            uid = str(user.get("userId") or user.get("user_id") or "").strip()
            recipient = {
                "open_id": open_id,
                "name": name,
                "type": recipient_type,
                "receive_id_type": "open_id",
                "platform": platform,
                "userId": uid,
                "user_id": uid,
            }
            if department:
                recipient["department"] = department
            recipients.append(recipient)
            logger.info(f"Added {permission} recipient from card-permission: {name} on {platform}")

        if not recipients:
            logger.warning(f'No recipients found via card-permission (permission="{permission}")')

        return self._collapse_personal_recipients(db_session, recipients)


    def get_recipients_for_company_highlights(self, db_session: Session) -> List[Dict[str, Any]]:
        """公司今日重点：优先策略名单；没配名单时走公司日报接收人。"""
        from app.services.notification_scene_catalog import (
            SCENE_COMPANY_HIGHLIGHTS,
            VARIANT_TODAY_HIGHLIGHTS,
        )
        from app.services.report_push_policy import load_report_push_policy

        user_ids = load_report_push_policy().override_user_ids(
            SCENE_COMPANY_HIGHLIGHTS, VARIANT_TODAY_HIGHLIGHTS
        )
        if user_ids:
            return self.recipients_from_user_ids(
                db_session, user_ids, recipient_type="named_recipient"
            )
        return self.get_recipients_for_company_daily_report(db_session)


    def get_recipients_for_company_weekly_report(
        self,
        db_session: Session
    ) -> List[Dict[str, Any]]:
        """
        获取公司周报推送的接收者

        规则：
        - 调用 OAuth 权限服务，查询拥有
          permission = notification:weekly_report_company:receive
          的用户作为接收人
        """
        return self.company_permission_recipients(db_session, PERM_WEEKLY_REPORT_COMPANY_RECEIVE)


    def _get_user_platform_for_notification(
        self,
        db_session: Session,
        recorder_name: str = None,
        recorder_id: str = None
    ) -> Optional[str]:
        """
        根据记录人信息获取推送平台
        
        Args:
            db_session: 数据库会话
            recorder_name: 记录人姓名
            recorder_id: 记录人ID
            
        Returns:
            推送平台名称 (feishu/lark) 或 None
        """
        try:
            # 1. 优先通过recorder_id查找用户档案
            recorder_profile = None
            
            if recorder_id:
                recorder_profile = pns_module().user_profile_repo.get_by_recorder_id(db_session, recorder_id)
                if recorder_profile:
                    logger.info(f"Found profile by recorder_id: {recorder_id} -> {recorder_profile.name} (platform: {recorder_profile.oauth_user.provider})")
            
            # 2. 如果recorder_id没找到，再尝试通过姓名查找
            if not recorder_profile and recorder_name:
                recorder_profile = pns_module().user_profile_repo.get_by_name(db_session, recorder_name)
                if recorder_profile:
                    logger.info(f"Found profile by name: {recorder_name} -> {recorder_profile.name} (platform: {recorder_profile.oauth_user.provider})")
            
            # 3. 获取用户的平台信息
            if recorder_profile and recorder_profile.oauth_user.provider:
                platform = recorder_profile.oauth_user.provider
                logger.info(f"Using user's platform for notification: {platform}")
                return platform
            else:
                logger.warning(f"No platform found for recorder: name={recorder_name}, id={recorder_id}")
                return None
                
        except Exception as e:
            logger.error(f"Error getting user platform for notification: {e}")
            return None


    def _get_collaborative_participants_recipients(
        self, 
        db_session: Session, 
        visit_record: Dict[str, Any]
    ) -> Dict[str, List[Dict[str, Any]]]:
        """
        获取协同参与人的推送接收者，按平台分组
        通过 ask_id 查 user_profiles 关联 oauth_accounts，取 platform 与 open_id
        
        Args:
            db_session: 数据库会话
            visit_record: 拜访记录数据
            
        Returns:
            按平台分组的协同参与人接收者列表
        """
        if not visit_record or not visit_record.get("collaborative_participants"):
            return {}
        
        collaborative_participants = visit_record.get("collaborative_participants", [])
        
        # 解析协同参与人数据
        from app.utils.participants_utils import parse_collaborative_participants_list
        try:
            collaborative_participants = parse_collaborative_participants_list(collaborative_participants)
        except Exception as e:
            logger.warning(f"Failed to parse collaborative participants: {collaborative_participants}, error: {e}")
            return {}
        
        if not collaborative_participants:
            return {}
        
        ask_ids: List[str] = []
        participants_by_ask_id: Dict[str, Dict[str, Any]] = {}
        for participant in collaborative_participants:
            if not isinstance(participant, dict):
                logger.warning(f"Invalid participant format: {participant}")
                continue
            name = participant.get("name")
            ask_id = participant.get("ask_id")
            if not name:
                logger.warning(f"Missing name field in participant: {participant}")
                continue
            if not ask_id:
                logger.info(f"Skipping external participant (no ask_id): {name}")
                continue
            ask_id = str(ask_id)
            ask_ids.append(ask_id)
            participants_by_ask_id[ask_id] = participant

        if not ask_ids:
            return {}

        profiles = pns_module().user_profile_repo.get_by_oauth_user_ids(db_session, ask_ids)
        profile_by_ask_id = {
            str(profile.oauth_user_id): profile
            for profile in profiles
            if profile.oauth_user_id
        }

        recipients_by_platform = {}
        for ask_id in dict.fromkeys(ask_ids):
            participant = participants_by_ask_id.get(ask_id) or {}
            name = participant.get("name")
            try:
                user_profile = profile_by_ask_id.get(ask_id)
                if not user_profile:
                    logger.warning(f"No user profile found for ask_id: {ask_id}, name: {name}")
                    continue
                
                oauth_user = user_profile.oauth_user
                if not oauth_user:
                    logger.warning(f"User profile missing oauth_user for ask_id: {ask_id}, name: {name}")
                    continue

                platform = oauth_user.provider
                open_id = oauth_push_receive_id(oauth_user)
                
                if not all([platform, open_id]):
                    logger.warning(f"User profile missing platform or open_id for ask_id: {ask_id}, name: {name}")
                    continue
                
                if platform not in [PLATFORM_FEISHU, PLATFORM_LARK, PLATFORM_DINGTALK, PLATFORM_WECOM]:
                    logger.warning(f"Unsupported platform for collaborative participant: {platform}")
                    continue
                
                recipient = {
                    "name": name,
                    "open_id": open_id,
                    "type": "collaborative_participant",
                    "platform": platform,
                    "receive_id_type": "open_id"
                }
                if user_profile.user_id:
                    recipient["user_id"] = str(user_profile.user_id)
                
                if platform not in recipients_by_platform:
                    recipients_by_platform[platform] = []
                recipients_by_platform[platform].append(recipient)
                
                logger.info(f"Added collaborative participant {name} ({platform}) to recipients")
                
            except Exception as e:
                logger.error(f"Error processing collaborative participant {participant}: {e}")
                continue
        
        return recipients_by_platform


    def get_recipients_for_sales_task(
        self,
        db_session: Session,
        task_assignee_name: str = None,
        task_assignee_id: str = None
    ) -> List[Dict[str, Any]]:
        """获取销售任务卡片推送的接收者 - 目前只推送给任务负责人"""
        
        recipients = []
        
        # 1. 查找任务负责人的档案
        assignee_profile = None
        
        if task_assignee_id:
            # 优先使用task_assignee_id查找
            assignee_profile = pns_module().user_profile_repo.get_by_recorder_id(db_session, task_assignee_id)
            if assignee_profile:
                logger.info(f"Found profile by task_assignee_id: {task_assignee_id} -> {assignee_profile.name}")
        
        if not assignee_profile and task_assignee_name:
            # 如果task_assignee_id没找到，使用姓名查找
            assignee_profile = pns_module().user_profile_repo.get_by_name(db_session, task_assignee_name)
            if assignee_profile:
                logger.info(f"Found profile by name: {task_assignee_name} -> {assignee_profile.name}")
        
        if not assignee_profile:
            logger.warning(f"No profile found for sales task assignee: name={task_assignee_name}, id={task_assignee_id}")
            return recipients
        
        # 2. 只添加任务负责人本人
        assignee_open_id = oauth_push_receive_id(assignee_profile.oauth_user)
        if assignee_open_id:
            recipients.append({
                "open_id": assignee_open_id,
                "name": assignee_profile.name or task_assignee_name or "Unknown",
                "type": "task_assignee",
                "department": assignee_profile.department,
                "receive_id_type": "open_id",
                "platform": assignee_profile.oauth_user.provider
            })
            logger.info(f"Found sales task assignee: {assignee_profile.name} ({assignee_profile.department}) with {assignee_profile.oauth_user.provider} open_id: {assignee_open_id}")
        else:
            logger.warning(f"Task assignee {task_assignee_name} (profile: {assignee_profile.name}) has no {assignee_profile.oauth_user.provider} open_id, cannot send sales task notification")
        
        return recipients

