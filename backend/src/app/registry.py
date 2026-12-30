"""
Handler registry: maps application handler types to per-request factories.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any, get_type_hints

from sqlalchemy.ext.asyncio import AsyncSession


class HandlerRegistry:
    """Resolves handlers from the bounded contexts' dependency containers."""

    def __init__(self) -> None:
        self._factories: dict[type, Callable[[AsyncSession], Any]] = {}

    def register_container(
        self, container_type: type, build: Callable[[AsyncSession], Any]
    ) -> None:
        """Register every ``get_*_handler`` method by its annotated return type."""
        for name, method in inspect.getmembers(container_type, inspect.isfunction):
            if not (name.startswith("get_") and name.endswith("_handler")):
                continue
            handler_type = get_type_hints(method)["return"]
            self._factories[handler_type] = lambda session, name=name: getattr(
                build(session), name
            )()

    def resolve[T](self, handler_type: type[T], session: AsyncSession) -> T:
        try:
            factory = self._factories[handler_type]
        except KeyError:
            raise LookupError(f"No container provides {handler_type.__name__}") from None
        return factory(session)
