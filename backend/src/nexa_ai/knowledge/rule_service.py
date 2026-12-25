"""Transactional application service for declarative knowledge rule persistence."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nexa_ai.core.exceptions import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from nexa_ai.core.orm import utc_now
from nexa_ai.core.repository import PageRequest
from nexa_ai.core.unit_of_work import UnitOfWork
from nexa_ai.knowledge.contracts import (
    MAX_DESCRIPTION_LENGTH,
    MAX_NAME_LENGTH,
    KnowledgeScope,
    KnowledgeStatus,
    _has_ascii_control_chars,
    _require_valid_utf8,
    normalize_knowledge_description,
    normalize_knowledge_name,
    normalize_knowledge_slug,
    validate_knowledge_metadata,
)
from nexa_ai.knowledge.models import KnowledgeRule
from nexa_ai.knowledge.repositories import (
    KnowledgeRuleRepository,
    KnowledgeSourceRepository,
)
from nexa_ai.knowledge.rules import (
    ConditionNode,
    KnowledgeRulePage,
    KnowledgeRuleSpec,
    RuleConclusion,
    normalize_rule_source_locator,
    parse_conclusions_ast,
    parse_condition_ast,
    validate_rule_ast,
    validate_rule_ast_schema_version,
    validate_rule_priority,
)
from nexa_ai.knowledge.services import (
    UNSET,
    _require_expected_version,
    _resolve_actor_scope,
    _UnsetType,
)


def _is_rule_slug_conflict(exc: IntegrityError) -> bool:
    diag = getattr(exc.orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    if constraint_name in {
        "uq_knowledge_rules_system_slug",
        "uq_knowledge_rules_owner_slug",
    }:
        return True
    msg = str(exc.orig).lower()
    return (
        "uq_knowledge_rules_system_slug" in msg
        or "uq_knowledge_rules_owner_slug" in msg
        or "unique constraint failed: knowledge_rules.slug" in msg
        or "unique constraint failed: knowledge_rules.owner_id, knowledge_rules.slug" in msg
    )


def _validate_and_lock_source(
    session: Session,
    *,
    source_id: uuid.UUID | None,
    source_locator: str | None,
    rule_scope: KnowledgeScope,
    actor_user_id: uuid.UUID | None,
) -> tuple[uuid.UUID | None, str]:
    clean_locator = normalize_rule_source_locator(source_locator)
    if source_id is None:
        if clean_locator:
            raise ValidationError(
                "source_locator cannot be set when source_id is null.",
                details={"field": "source_locator"},
            )
        return None, ""
    if not isinstance(source_id, uuid.UUID):
        raise ValidationError(
            "source_id must be a UUID.",
            details={"field": "source_id"},
        )
    source_repo = KnowledgeSourceRepository(session)
    locked_sources = source_repo.get_visible_by_ids_for_update(
        [source_id],
        actor_user_id=actor_user_id,
    )
    source = locked_sources[0] if locked_sources else None
    if source is None:
        raise NotFoundError("Knowledge source not found.")
    if rule_scope == "system" and source.scope != "system":
        raise ValidationError(
            "System rules can only reference system-scoped sources.",
            details={"field": "source_id"},
        )
    return source.id, clean_locator


def _enforce_rule_required_scope(
    rule: KnowledgeRule,
    *,
    required_scope: KnowledgeScope | None,
) -> None:
    if required_scope is not None and rule.scope != required_scope:
        raise NotFoundError("Knowledge rule not found.")


def _assert_rule_mutation_permission(
    rule: KnowledgeRule,
    *,
    actor_user_id: uuid.UUID | None,
    is_admin: bool,
) -> None:
    if rule.scope == "system":
        if not is_admin:
            raise PermissionDeniedError(
                "Only administrators can modify system knowledge rule records."
            )
        return
    if actor_user_id is None or rule.owner_id != actor_user_id:
        raise NotFoundError("Knowledge rule not found.")


class KnowledgeRuleService:
    """Transactional application service for declarative knowledge rules.

    Canonical Lock Ordering:
        1. ``knowledge_sources`` rows locked ``FOR UPDATE`` (when provenance is set/changed)
        2. ``knowledge_rules`` row locked ``FOR UPDATE``
    """

    def __init__(self, uow_factory: Callable[[], UnitOfWork]) -> None:
        self._uow_factory = uow_factory

    def create_rule(
        self,
        *,
        slug: str,
        name: str,
        condition: ConditionNode | Mapping[str, Any],
        conclusions: Sequence[RuleConclusion | Mapping[str, Any]],
        description: str | None = None,
        is_enabled: bool = True,
        priority: int = 0,
        source_id: uuid.UUID | None = None,
        source_locator: str = "",
        metadata: Mapping[str, Any] | None = None,
        scope: KnowledgeScope = "user",
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
    ) -> KnowledgeRuleSpec:
        """Create and persist a validated user- or system-scoped declarative rule."""
        owner_id = _resolve_actor_scope(
            scope=scope,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
        )
        if not isinstance(is_enabled, bool):
            raise ValidationError(
                "is_enabled must be a boolean.",
                details={"field": "is_enabled"},
            )
        clean_slug = normalize_knowledge_slug(slug)
        clean_name = normalize_knowledge_name(name, max_length=MAX_NAME_LENGTH)
        clean_desc = normalize_knowledge_description(
            description,
            max_length=MAX_DESCRIPTION_LENGTH,
        )
        clean_priority = validate_rule_priority(priority)
        clean_meta = validate_knowledge_metadata(metadata)
        validated_ast = validate_rule_ast(
            condition,
            conclusions,
            rule_scope=scope,
        )

        with self._uow_factory() as uow:
            clean_source_id, clean_locator = _validate_and_lock_source(
                uow.session,
                source_id=source_id,
                source_locator=source_locator,
                rule_scope=scope,
                actor_user_id=actor_user_id,
            )
            repo = KnowledgeRuleRepository(uow.session)
            rule = KnowledgeRule(
                slug=clean_slug,
                name=clean_name,
                description=clean_desc,
                scope=scope,
                owner_id=owner_id,
                status="active",
                is_enabled=is_enabled,
                priority=clean_priority,
                specificity=validated_ast.specificity,
                ast_schema_version=validated_ast.ast_schema_version,
                condition_ast=validated_ast.condition_json,
                conclusions_ast=validated_ast.conclusions_json,
                source_id=clean_source_id,
                source_locator=clean_locator,
                version=1,
                metadata_json=clean_meta,
            )
            repo.add(rule)
            try:
                uow.session.flush()
                uow.commit()
            except IntegrityError as exc:
                uow.rollback()
                if _is_rule_slug_conflict(exc):
                    raise ConflictError(
                        "Knowledge rule slug already exists in this scope.",
                        error_code="knowledge_rule_slug_conflict",
                    ) from exc
                raise
            uow.session.refresh(rule)
            return KnowledgeRuleSpec.from_orm_model(rule)

    def get_rule(
        self,
        rule_id: uuid.UUID,
        *,
        actor_user_id: uuid.UUID | None = None,
    ) -> KnowledgeRuleSpec:
        """Retrieve a visible non-deleted declarative rule."""
        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            rule = repo.get_visible_by_id(rule_id, actor_user_id=actor_user_id)
            if rule is None:
                raise NotFoundError("Knowledge rule not found.")
            return KnowledgeRuleSpec.from_orm_model(rule)

    def list_rules(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        limit: int = 50,
        offset: int = 0,
        scope: KnowledgeScope | None = None,
        status: KnowledgeStatus | None = None,
        is_enabled: bool | None = None,
        query: str = "",
    ) -> KnowledgeRulePage:
        """List non-deleted (or status-filtered) rules visible to ``actor_user_id``."""
        if not isinstance(query, str):
            raise ValidationError("query must be a string.", details={"field": "query"})
        _require_valid_utf8(query, field="query")
        if _has_ascii_control_chars(query):
            raise ValidationError(
                "query cannot contain control characters.",
                details={"field": "query"},
            )
        if len(query) > 200:
            raise ValidationError("query cannot exceed 200 characters.", details={"field": "query"})
        page_req = PageRequest(limit=limit, offset=offset)
        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            page = repo.list_visible(
                actor_user_id=actor_user_id,
                page=page_req,
                scope=scope,
                status=status,
                is_enabled=is_enabled,
                query=query,
            )
            return KnowledgeRulePage(
                items=tuple(KnowledgeRuleSpec.from_orm_model(item) for item in page.items),
                total=page.total,
                limit=page.limit,
                offset=page.offset,
            )

    def list_runnable_rules(
        self,
        *,
        actor_user_id: uuid.UUID | None = None,
        include_system: bool = True,
        limit: int = 200,
    ) -> tuple[KnowledgeRuleSpec, ...]:
        """Return bounded active & enabled rules ordered deterministically for future inference."""
        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            rows = repo.list_runnable(
                actor_user_id=actor_user_id,
                include_system=include_system,
                limit=limit,
            )
            return tuple(KnowledgeRuleSpec.from_orm_model(item) for item in rows)

    def update_rule(
        self,
        rule_id: uuid.UUID,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        condition: ConditionNode | Mapping[str, Any] | None = None,
        conclusions: Sequence[RuleConclusion | Mapping[str, Any]] | None = None,
        is_enabled: bool | None = None,
        priority: int | None = None,
        source_id: uuid.UUID | None | _UnsetType = UNSET,
        source_locator: str | None | _UnsetType = UNSET,
        metadata: Mapping[str, Any] | None = None,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRuleSpec:
        """Update mutable fields and/or AST on a rule with ``expected_version`` concurrency."""
        _require_expected_version(expected_version)

        if is_enabled is not None and not isinstance(is_enabled, bool):
            raise ValidationError(
                "is_enabled must be a boolean.",
                details={"field": "is_enabled"},
            )
        clean_name = (
            normalize_knowledge_name(name, max_length=MAX_NAME_LENGTH)
            if name is not None
            else None
        )
        clean_desc = (
            normalize_knowledge_description(
                description,
                max_length=MAX_DESCRIPTION_LENGTH,
            )
            if description is not None
            else None
        )
        clean_priority = validate_rule_priority(priority) if priority is not None else None
        clean_meta = validate_knowledge_metadata(metadata) if metadata is not None else None

        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            locked_new_source_id: uuid.UUID | None | _UnsetType = UNSET
            resolved_new_locator: str | _UnsetType = UNSET
            locked_src = None
            if not isinstance(source_id, _UnsetType) and source_id is not None:
                if not isinstance(source_id, uuid.UUID):
                    raise ValidationError(
                        "source_id must be a UUID.",
                        details={"field": "source_id"},
                    )
                # Pre-check rule visibility, scope, and mutation permission before acquiring a
                # shared knowledge_sources lock; preserve canonical source -> rule lock order.
                pre_rule = repo.get_visible_by_id(
                    rule_id,
                    actor_user_id=actor_user_id,
                    for_update=False,
                )
                if pre_rule is None:
                    raise NotFoundError("Knowledge rule not found.")
                _enforce_rule_required_scope(pre_rule, required_scope=required_scope)
                _assert_rule_mutation_permission(
                    pre_rule,
                    actor_user_id=actor_user_id,
                    is_admin=is_admin,
                )
                src_repo = KnowledgeSourceRepository(uow.session)
                locked_srcs = src_repo.get_visible_by_ids_for_update(
                    [source_id],
                    actor_user_id=actor_user_id,
                )
                locked_src = locked_srcs[0] if locked_srcs else None
                if locked_src is None:
                    raise NotFoundError("Knowledge source not found.")
                locked_new_source_id = locked_src.id
                uow.session.expire(pre_rule)
            elif not isinstance(source_id, _UnsetType):
                locked_new_source_id = None

            rule = repo.get_visible_by_id(
                rule_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if rule is None:
                raise NotFoundError("Knowledge rule not found.")
            _enforce_rule_required_scope(rule, required_scope=required_scope)
            _assert_rule_mutation_permission(
                rule,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
            )
            if rule.version != expected_version:
                raise ConflictError(
                    "Knowledge rule version conflict.",
                    error_code="knowledge_version_conflict",
                )
            if condition is None or conclusions is None:
                validate_rule_ast_schema_version(rule.ast_schema_version)

            if rule.status != "active" and is_enabled is True:
                raise ValidationError(
                    "Archived rule cannot be enabled.",
                    details={"field": "is_enabled"},
                )

            # Complete source provenance cross-checks now that rule scope & target source are known.
            effective_scope: KnowledgeScope = rule.scope  # type: ignore[assignment]
            if not isinstance(locked_new_source_id, _UnsetType):
                if locked_new_source_id is not None:
                    assert locked_src is not None
                    if effective_scope == "system" and locked_src.scope != "system":
                        raise ValidationError(
                            "System rules can only reference system-scoped sources.",
                            details={"field": "source_id"},
                        )
                    loc_input = (
                        rule.source_locator
                        if isinstance(source_locator, _UnsetType)
                        else source_locator
                    )
                    resolved_new_locator = normalize_rule_source_locator(loc_input)
                else:
                    if not isinstance(source_locator, _UnsetType):
                        clean_loc = normalize_rule_source_locator(source_locator)
                        if clean_loc:
                            raise ValidationError(
                                "source_locator cannot be set when source_id is null.",
                                details={"field": "source_locator"},
                            )
                    resolved_new_locator = ""
            elif not isinstance(source_locator, _UnsetType):
                clean_loc = normalize_rule_source_locator(source_locator)
                if rule.source_id is None and clean_loc:
                    raise ValidationError(
                        "source_locator cannot be set when source_id is null.",
                        details={"field": "source_locator"},
                    )
                resolved_new_locator = clean_loc

            changed = False
            if clean_name is not None and clean_name != rule.name:
                rule.name = clean_name
                changed = True
            if clean_desc is not None and clean_desc != rule.description:
                rule.description = clean_desc
                changed = True
            if is_enabled is not None and is_enabled != rule.is_enabled:
                rule.is_enabled = is_enabled
                changed = True
            if clean_priority is not None and clean_priority != rule.priority:
                rule.priority = clean_priority
                changed = True
            if clean_meta is not None and clean_meta != rule.metadata_json:
                rule.metadata_json = clean_meta
                changed = True

            if not isinstance(locked_new_source_id, _UnsetType) and (
                locked_new_source_id != rule.source_id
            ):
                rule.source_id = locked_new_source_id
                changed = True
            if not isinstance(resolved_new_locator, _UnsetType) and (
                resolved_new_locator != rule.source_locator
            ):
                rule.source_locator = resolved_new_locator
                changed = True

            if condition is not None or conclusions is not None:
                eff_condition = (
                    condition
                    if condition is not None
                    else parse_condition_ast(rule.condition_ast)
                )
                eff_conclusions = (
                    conclusions
                    if conclusions is not None
                    else parse_conclusions_ast(rule.conclusions_ast)
                )
                validated_ast = validate_rule_ast(
                    eff_condition,
                    eff_conclusions,
                    rule_scope=effective_scope,
                )
                if (
                    validated_ast.condition_json != rule.condition_ast
                    or validated_ast.conclusions_json != rule.conclusions_ast
                    or validated_ast.specificity != rule.specificity
                    or validated_ast.ast_schema_version != rule.ast_schema_version
                ):
                    rule.condition_ast = validated_ast.condition_json
                    rule.conclusions_ast = validated_ast.conclusions_json
                    rule.specificity = validated_ast.specificity
                    rule.ast_schema_version = validated_ast.ast_schema_version
                    changed = True

            if changed:
                rule.version += 1
                uow.session.flush()
                uow.commit()
                uow.session.refresh(rule)
            return KnowledgeRuleSpec.from_orm_model(rule)

    def set_rule_enabled(
        self,
        rule_id: uuid.UUID,
        *,
        expected_version: int,
        is_enabled: bool,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRuleSpec:
        """Enable or disable a declarative rule with ``expected_version`` concurrency."""
        return self.update_rule(
            rule_id,
            expected_version=expected_version,
            is_enabled=is_enabled,
            actor_user_id=actor_user_id,
            is_admin=is_admin,
            required_scope=required_scope,
        )

    def archive_rule(
        self,
        rule_id: uuid.UUID,
        *,
        expected_version: int,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRuleSpec:
        """Archive a rule, forcing ``is_enabled=False`` (idempotent if already archived)."""
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            rule = repo.get_visible_by_id(
                rule_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if rule is None:
                raise NotFoundError("Knowledge rule not found.")
            _enforce_rule_required_scope(rule, required_scope=required_scope)
            _assert_rule_mutation_permission(
                rule,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
            )
            if rule.version != expected_version:
                raise ConflictError(
                    "Knowledge rule version conflict.",
                    error_code="knowledge_version_conflict",
                )
            validate_rule_ast_schema_version(rule.ast_schema_version)
            if rule.status == "archived" and rule.is_enabled is False:
                return KnowledgeRuleSpec.from_orm_model(rule)

            rule.status = "archived"
            rule.is_enabled = False
            rule.deleted_at = None
            rule.version += 1
            uow.session.flush()
            uow.commit()
            uow.session.refresh(rule)
            return KnowledgeRuleSpec.from_orm_model(rule)

    def delete_rule(
        self,
        rule_id: uuid.UUID,
        *,
        expected_version: int,
        actor_user_id: uuid.UUID | None = None,
        is_admin: bool = False,
        required_scope: KnowledgeScope | None = None,
    ) -> KnowledgeRuleSpec:
        """Soft-delete a visible rule, forcing ``is_enabled=False``."""
        _require_expected_version(expected_version)

        with self._uow_factory() as uow:
            repo = KnowledgeRuleRepository(uow.session)
            rule = repo.get_visible_by_id(
                rule_id,
                actor_user_id=actor_user_id,
                for_update=True,
            )
            if rule is None:
                raise NotFoundError("Knowledge rule not found.")
            _enforce_rule_required_scope(rule, required_scope=required_scope)
            _assert_rule_mutation_permission(
                rule,
                actor_user_id=actor_user_id,
                is_admin=is_admin,
            )
            if rule.version != expected_version:
                raise ConflictError(
                    "Knowledge rule version conflict.",
                    error_code="knowledge_version_conflict",
                )
            validate_rule_ast_schema_version(rule.ast_schema_version)
            rule.status = "deleted"
            rule.is_enabled = False
            rule.deleted_at = utc_now()
            rule.version += 1
            uow.session.flush()
            uow.commit()
            uow.session.refresh(rule)
            return KnowledgeRuleSpec.from_orm_model(rule)
