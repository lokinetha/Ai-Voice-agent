"""
Frozen JSON copies of a mapped object together with the child rows it owns.

Used to keep published versions unchanged while the live rows move on.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, inspect
from sqlalchemy.orm import DeclarativeBase, RelationshipDirection


def to_snapshot(model: DeclarativeBase) -> dict[str, Any]:
    """Copy every column and owned child of ``model`` into JSON-safe data."""
    mapper = inspect(type(model))
    data: dict[str, Any] = {}
    for column in mapper.column_attrs:
        value = getattr(model, column.key)
        data[column.key] = value.isoformat() if isinstance(value, datetime) else value
    for relation in mapper.relationships:
        if relation.direction is RelationshipDirection.ONETOMANY:
            data[relation.key] = [to_snapshot(child) for child in getattr(model, relation.key)]
    return data


def from_snapshot[M: DeclarativeBase](model_type: type[M], data: dict[str, Any]) -> M:
    """Rebuild a detached ``model_type`` object from ``to_snapshot`` data."""
    mapper = inspect(model_type)
    values: dict[str, Any] = {}
    for column in mapper.column_attrs:
        if column.key not in data:
            continue  # the column was added after this snapshot was taken
        value = data[column.key]
        if value is not None and isinstance(column.columns[0].type, DateTime):
            value = datetime.fromisoformat(value)
        values[column.key] = value
    for relation in mapper.relationships:
        if relation.direction is RelationshipDirection.ONETOMANY:
            values[relation.key] = [
                from_snapshot(relation.mapper.class_, child) for child in data.get(relation.key, [])
            ]
    return model_type(**values)
