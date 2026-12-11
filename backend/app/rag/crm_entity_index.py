"""CRM entity and review-session knowledge-graph and vector indexing are retired."""

from typing import Any

from app.rag.types import CrmDataType

REVIEW_CRM_DATA_TYPES = frozenset(
    {
        CrmDataType.REVIEW_SESSION.value,
        CrmDataType.REVIEW_SNAPSHOT.value,
        CrmDataType.REVIEW_RISK_PROGRESS.value,
    }
)

CRM_ENTITY_DATA_TYPES = frozenset(
    member.value for member in CrmDataType if member.value not in REVIEW_CRM_DATA_TYPES
)

RETIRED_CRM_DATA_TYPES = frozenset(member.value for member in CrmDataType)

CRM_ENTITY_INDEX_SKIP_RESULT = "skipped: crm indexing disabled"


def normalize_crm_meta_value(value: Any) -> str | None:
    if value is None:
        return None
    normalized = str(getattr(value, "value", value) or "").strip()
    return normalized or None


def is_review_crm_data_type(value: Any) -> bool:
    return normalize_crm_meta_value(value) in REVIEW_CRM_DATA_TYPES


def metadata_of(obj: Any) -> dict:
    meta = getattr(obj, "meta", None)
    if not isinstance(meta, dict):
        meta = getattr(obj, "metadata", None)
    if not isinstance(meta, dict):
        node = getattr(obj, "node", None)
        if node is not None:
            meta = getattr(node, "metadata", None)
    return meta if isinstance(meta, dict) else {}


def is_crm_entity_metadata(meta: Any) -> bool:
    """True for retired CRM entity and review-session index records."""
    if not isinstance(meta, dict):
        return False
    data_type = normalize_crm_meta_value(meta.get("crm_data_type"))
    if data_type in RETIRED_CRM_DATA_TYPES:
        return True
    category = normalize_crm_meta_value(meta.get("category"))
    return category == "crm"


def strip_crm_entity_nodes(nodes: list) -> list:
    return [node for node in nodes or [] if not is_crm_entity_metadata(metadata_of(node))]


def strip_retrieved_graph_node(node: Any) -> None:
    if node is None:
        return
    entities = list(getattr(node, "entities", None) or [])
    relationships = list(getattr(node, "relationships", None) or [])
    kept_entities = [entity for entity in entities if not is_crm_entity_metadata(metadata_of(entity))]
    removed_ids = {entity.id for entity in entities} - {entity.id for entity in kept_entities}
    kept_relationships = []
    for relationship in relationships:
        if is_crm_entity_metadata(metadata_of(relationship)):
            continue
        if getattr(relationship, "source_entity_id", None) in removed_ids:
            continue
        if getattr(relationship, "target_entity_id", None) in removed_ids:
            continue
        kept_relationships.append(relationship)
    node.entities = kept_entities
    node.relationships = kept_relationships
    for child in getattr(node, "children", None) or []:
        strip_retrieved_graph_node(child)
