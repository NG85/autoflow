from typing import List, Optional

from sqlalchemy import or_, text

from app.core.dialect_sql import (
    json_array_object_id_equals,
    json_object_field,
    json_object_field_is_array,
    ordered_distinct_agg,
    raise_group_concat_limit,
)
from sqlmodel import Session, select

from app.models.crm_accounts import CRMAccount
from app.repositories.base_repo import BaseRepo
from app.utils.crm_account_tags import (
    AccountTagOption,
    account_tags_from_json_value,
    merge_distinct_account_tags,
    parse_account_tags,
)


_CRM_ACCOUNT_FILTER_OPTION_SEP = "\x1e"


def _split_group_concat(value: Optional[str]) -> List[str]:
    if not value:
        return []
    return [part for part in value.split(_CRM_ACCOUNT_FILTER_OPTION_SEP) if part]


class CRMAccountRepo(BaseRepo):
    model_cls = CRMAccount

    def get_by_unique_id(self, db_session: Session, unique_id: str) -> Optional[CRMAccount]:
        """根据唯一ID获取客户信息"""
        query = select(CRMAccount).where(CRMAccount.unique_id == unique_id)
        return db_session.exec(query).first()

    def get_by_account_ids(self, db_session: Session, account_ids: List[str]) -> List[CRMAccount]:
        """根据客户ID列表批量获取客户信息"""
        if not account_ids:
            return []

        query = select(CRMAccount).where(CRMAccount.unique_id.in_(account_ids))
        return db_session.exec(query).all()

    def get_accounts_by_person_in_charge(self, db_session: Session, person_in_charge: str) -> List[CRMAccount]:
        """根据负责人获取客户列表"""
        query = select(CRMAccount).where(CRMAccount.person_in_charge == person_in_charge)
        return db_session.exec(query).all()

    def get_accounts_by_department(self, db_session: Session, department: str) -> List[CRMAccount]:
        """根据部门获取客户列表"""
        query = select(CRMAccount).where(CRMAccount.department == department)
        return db_session.exec(query).all()

    def list_distinct_tags_by_account_ids(
        self,
        db_session: Session,
        account_ids: List[str],
    ) -> List[AccountTagOption]:
        if not account_ids:
            return []
        scoped_ids = list({account_id.strip() for account_id in account_ids if account_id and account_id.strip()})
        if not scoped_ids:
            return []
        return self.list_distinct_tags_for_account_id_select(
            db_session,
            select(CRMAccount.unique_id).where(CRMAccount.unique_id.in_(scoped_ids)),
        )

    def list_distinct_tags_for_account_id_select(
        self,
        db_session: Session,
        account_id_select,
    ) -> List[AccountTagOption]:
        """Distinct tags for accounts in ``account_id_select``, reading only ``extra.tags``."""
        tags_value = json_object_field(CRMAccount.extra, "tags")
        rows = db_session.exec(
            select(tags_value)
            .where(CRMAccount.unique_id.in_(account_id_select))
            .where(CRMAccount.extra.is_not(None))
            .where(json_object_field_is_array(CRMAccount.extra, "tags"))
        ).all()
        tags: list[AccountTagOption] = []
        for raw in rows:
            tags.extend(account_tags_from_json_value(raw))
        return merge_distinct_account_tags(tags)

    def select_account_ids_by_tag_ids(
        self,
        tag_ids: List[str],
        *,
        account_id_select=None,
        account_ids: Optional[List[str]] = None,
    ):
        """Selectable of ``crm_accounts.unique_id`` matching tags. None when no usable tag id."""
        normalized = list({tag_id.strip() for tag_id in tag_ids if tag_id and tag_id.strip()})
        if not normalized:
            return None

        not_deleted = or_(CRMAccount.delete_flag == 0, CRMAccount.delete_flag.is_(None))
        has_tags_array = json_object_field_is_array(CRMAccount.extra, "tags")
        tag_match = or_(
            *[
                json_array_object_id_equals(CRMAccount.extra, "tags", tag_id)
                for tag_id in normalized
            ]
        )
        query = (
            select(CRMAccount.unique_id)
            .where(not_deleted)
            .where(CRMAccount.extra.is_not(None))
            .where(has_tags_array)
            .where(tag_match)
            .distinct()
        )
        if account_id_select is not None:
            query = query.where(CRMAccount.unique_id.in_(account_id_select))
        elif account_ids:
            scoped_ids = list({account_id.strip() for account_id in account_ids if account_id and account_id.strip()})
            if not scoped_ids:
                return None
            query = query.where(CRMAccount.unique_id.in_(scoped_ids))
        return query

    def get_distinct_customer_levels(self, db_session: Session) -> List[str]:
        """查询 crm_accounts，聚合 customer_level 去重值。"""
        raise_group_concat_limit(db_session)
        row = db_session.exec(
            text(
                f"""
                SELECT {ordered_distinct_agg("customer_level")}
                FROM crm_accounts
                WHERE (delete_flag = 0 OR delete_flag IS NULL)
                """
            ),
            params={"sep": _CRM_ACCOUNT_FILTER_OPTION_SEP},
        ).one()
        if row is None:
            return []
        return _split_group_concat(row[0])

    def list_all_distinct_tags(self, db_session: Session) -> List[AccountTagOption]:
        not_deleted = or_(CRMAccount.delete_flag == 0, CRMAccount.delete_flag.is_(None))
        has_tags_array = json_object_field_is_array(CRMAccount.extra, "tags")
        rows = db_session.exec(
            select(CRMAccount.extra)
            .where(not_deleted)
            .where(CRMAccount.extra.is_not(None))
            .where(has_tags_array)
        ).all()
        tags: list[AccountTagOption] = []
        for extra in rows:
            tags.extend(parse_account_tags(extra))
        return merge_distinct_account_tags(tags)

    def get_account_unique_ids_by_tag_ids(
        self,
        db_session: Session,
        tag_ids: List[str],
        *,
        account_ids: Optional[List[str]] = None,
    ) -> List[str]:
        query = self.select_account_ids_by_tag_ids(tag_ids, account_ids=account_ids)
        if query is None:
            return []
        rows = db_session.exec(query).all()
        return [str(row) for row in rows if row]


crm_account_repo = CRMAccountRepo()
