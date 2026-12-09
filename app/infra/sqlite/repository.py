from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from sqlalchemy import Boolean, DateTime, String, asc, cast, desc, func, inspect, select
from sqlalchemy.orm import Session
from sqlalchemy.types import TypeDecorator

from app.core.errors import InvalidFilterError
from app.infra.sqlite import Base

ModelT = TypeVar("ModelT", bound=Base)
EntityT = TypeVar("EntityT")

_BOOL_TRUE = {"true", "1", "yes"}
_BOOL_FALSE = {"false", "0", "no"}

_DATE_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_date_value(value: Any) -> bool:
    if isinstance(value, str):
        if "," in value:
            return all(
                not v.strip() or bool(_DATE_PATTERN.match(v.strip()))
                for v in value.split(",")
            )
        return bool(_DATE_PATTERN.match(value))
    if isinstance(value, (list, tuple, set)) and value:
        return all(isinstance(v, str) and bool(_DATE_PATTERN.match(v)) for v in value)
    return False


def _parse_iso_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        raise InvalidFilterError(f"Invalid datetime value: {value!r}")
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise InvalidFilterError(f"Invalid datetime value: {value!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _coerce_datetime_value(op: str, value: Any) -> Any:
    if value is None:
        return None
    if op == "between":
        parts = value.split(",") if isinstance(value, str) else list(value)
        if len(parts) != 2:
            raise InvalidFilterError(f"Invalid datetime range value: {value!r}")
        return [
            _parse_iso_datetime(part)
            if isinstance(part, datetime) or (isinstance(part, str) and part.strip())
            else None
            for part in parts
        ]
    if op == "in":
        vals = value if isinstance(value, list) else [value]
        return [_parse_iso_datetime(v) for v in vals]
    return _parse_iso_datetime(value)


@dataclass
class BaseSqliteRepository(Generic[ModelT, EntityT]):  # noqa: UP046
    session: Session
    model: type[ModelT]

    # ------------------------------------------------------------------
    # Subclass contract
    # ------------------------------------------------------------------

    def _serialize(self, entity: EntityT) -> ModelT:  # pragma: no cover
        raise NotImplementedError

    def _load(self, model: ModelT) -> EntityT:  # pragma: no cover
        raise NotImplementedError

    # ------------------------------------------------------------------
    # Query engine
    # ------------------------------------------------------------------

    def _resolve_column(self, field: str) -> tuple[Any, list[Any]]:
        """Return (column, join models in order) for a field name or dot-path."""
        if "." not in field:
            mapper = inspect(self.model)
            if field not in {c.key for c in mapper.columns}:
                raise InvalidFilterError(f"Unknown filter field: '{field}'")
            return getattr(self.model, field), []

        current_model = self.model
        join_models: list[Any] = []
        parts = field.split(".")
        for index, part in enumerate(parts):
            mapper = inspect(current_model)
            is_last = index == len(parts) - 1
            if is_last:
                if part not in {c.key for c in mapper.columns}:
                    parent = parts[index - 1]
                    raise InvalidFilterError(f"Unknown field '{part}' on '{parent}'")
                return getattr(current_model, part), join_models
            rel_prop = mapper.relationships.get(part)
            if rel_prop is None or not rel_prop.info.get("filterable"):
                raise InvalidFilterError(
                    f"Unknown or non-filterable relationship: '{part}'"
                )
            current_model = rel_prop.mapper.class_
            join_models.append(current_model)
        raise InvalidFilterError(f"Unknown filter field: '{field}'")

    def _join_related(self, stmt: Any, models: list[Any], joins: set[Any]) -> Any:
        for model in models:
            if model not in joins:
                stmt = stmt.join(model, isouter=True)
                joins.add(model)
        return stmt

    def _coerce_value(self, column: Any, value: Any) -> Any:
        """Coerce string 'true'/'false' to bool when the column is Boolean."""
        try:
            col_type = column.property.columns[0].type
        except Exception:
            return value
        if isinstance(col_type, Boolean) and isinstance(value, str):
            if value.lower() in _BOOL_TRUE:
                return True
            if value.lower() in _BOOL_FALSE:
                return False
        return value

    def _apply_filters(
        self, stmt: Any, joins: set[Any] | None = None, **filters: Any
    ) -> Any:
        """Apply filters with optional operator suffix (field__op)."""
        if joins is None:
            joins = set()
        for key, value in filters.items():
            if "__" in key:
                field, op = key.rsplit("__", 1)
            else:
                field, op = key, "eq"

            column, join_models = self._resolve_column(field)
            if op != "has":
                stmt = self._join_related(stmt, join_models, joins)

            value = self._coerce_value(column, value)

            try:
                col_type = column.property.columns[0].type
            except Exception:
                col_type = getattr(column, "type", None)

            real_type = (
                col_type.impl if isinstance(col_type, TypeDecorator) else col_type
            )

            if isinstance(real_type, DateTime):
                if _is_date_value(value):
                    column = cast(func.date(column), String)
                elif op == "ilike":
                    raise InvalidFilterError(
                        "Operator 'ilike' is not supported for datetime fields"
                    )
                else:
                    value = _coerce_datetime_value(op, value)

            if op == "eq":
                stmt = stmt.where(column == value)
            elif op == "ne":
                stmt = stmt.where(column != value)
            elif op == "ilike":
                stmt = stmt.where(column.ilike(value))
            elif op == "in":
                vals = value if isinstance(value, list) else [value]
                stmt = stmt.where(column.in_(vals))
            elif op == "lt":
                stmt = stmt.where(column < value)
            elif op == "gt":
                stmt = stmt.where(column > value)
            elif op == "between":
                vals = value.split(",") if isinstance(value, str) else value
                if len(vals) == 2:
                    if vals[0] and vals[1]:
                        stmt = stmt.where(column.between(vals[0], vals[1]))
                    elif vals[0]:
                        stmt = stmt.where(column >= vals[0])
                    elif vals[1]:
                        stmt = stmt.where(column <= vals[1])
            elif op == "has":
                parts = field.split(".")
                if len(parts) != 2:
                    raise InvalidFilterError(
                        f"Operator 'has' requires a 'relationship.field' path, "
                        f"got '{field}'"
                    )
                rel_attr = getattr(self.model, parts[0])
                stmt = stmt.where(rel_attr.has(column == value))
            else:
                raise InvalidFilterError(f"Unknown filter operator: '{op}'")
        return stmt

    def _apply_sort(
        self, stmt: Any, sort_by: list[str], joins: set[Any] | None = None
    ) -> Any:
        if joins is None:
            joins = set()
        for sort_key in sort_by:
            descending = sort_key.startswith("-")
            field = sort_key.lstrip("-")
            column, join_models = self._resolve_column(field)
            stmt = self._join_related(stmt, join_models, joins)
            stmt = stmt.order_by(desc(column) if descending else asc(column))
        return stmt

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def read_many(
        self,
        limit: int | None = None,
        offset: int | None = None,
        sort_by: list[str] | None = None,
        **filters: Any,
    ) -> list[EntityT]:
        stmt = select(self.model)
        joins: set[Any] = set()
        stmt = self._apply_filters(stmt, joins, **filters)
        if sort_by:
            stmt = self._apply_sort(stmt, sort_by, joins)
        if offset is not None:
            stmt = stmt.offset(offset)
        if limit is not None:
            stmt = stmt.limit(limit)
        rows: list[ModelT] = list(self.session.execute(stmt).scalars().all())
        return [self._load(row) for row in rows]

    def read_one(self, id: str) -> EntityT | None:  # noqa: A002
        row = self.session.get(self.model, id)
        if row is None:
            return None
        return self._load(row)

    def count(self, **filters: Any) -> int:
        stmt = select(func.count()).select_from(self.model)
        stmt = self._apply_filters(stmt, **filters)
        result: int = self.session.execute(stmt).scalar_one()
        return result

    def exists(self, **filters: Any) -> bool:
        return self.count(**filters) > 0

    def create_one(self, entity: EntityT) -> EntityT:
        model = self._serialize(entity)
        self.session.add(model)
        self.session.flush()
        return self._load(model)

    def update_one(self, id: str, entity: EntityT) -> EntityT:  # noqa: A002
        row = self.session.get(self.model, id)
        if row is None:
            raise ValueError(f"Record with id '{id}' not found")
        updated = self._serialize(entity)
        pk_names = {c.key for c in self.model.__table__.primary_key}
        for col in self.model.__table__.columns:
            if col.key not in pk_names:
                setattr(row, col.key, getattr(updated, col.key))
        self.session.flush()
        return self._load(row)

    def delete_one(self, id: str) -> None:  # noqa: A002
        row = self.session.get(self.model, id)
        if row is not None:
            self.session.delete(row)
            self.session.flush()
