"""
Integration tests for SqlAlchemyUserRepository on a real PostgreSQL schema.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable

import pytest
from app.database import Database
from identity.domain.entities.user import User
from identity.domain.factories.user_factory import UserFactory
from identity.domain.repositories.user_repository import EmailAlreadyRegisteredError
from identity.domain.value_objects.email import Email
from identity.domain.value_objects.password_hash import PasswordHash
from identity.domain.value_objects.user_role import UserRole
from identity.infrastructure.persistence.sqlalchemy_user_repository import (
    SqlAlchemyUserRepository,
)
from shared.kernel.value_objects import TenantId


def new_user(email: str | None = None) -> User:
    return UserFactory.create(
        email=Email(email or f"{uuid.uuid4().hex}@example.com"),
        password_hash=PasswordHash("pbkdf2_sha256$1$salt$hash"),
        tenant_id=TenantId(),
        role=UserRole.owner(),
    )


def run(database_url: str, scenario: Callable[[Database], Awaitable[None]]) -> None:
    async def main() -> None:
        database = Database(database_url, pooled=False)
        try:
            await scenario(database)
        finally:
            await database.dispose()

    asyncio.run(main())


async def save(database: Database, user: User) -> None:
    async with database.session() as session:
        await SqlAlchemyUserRepository(session).save(user)
        await session.commit()


async def load(database: Database, user: User) -> User | None:
    async with database.session() as session:
        return await SqlAlchemyUserRepository(session).get_by_id(user.id)


def state(user: User) -> tuple[object, ...]:
    return (
        user.id, user.email, user.password_hash, user.role,
        user.tenant_id, user.created_at, user.last_login,
    )


def test_round_trip_update_and_delete(database_url: str) -> None:
    async def scenario(database: Database) -> None:
        user = new_user()
        await save(database, user)
        loaded = await load(database, user)
        assert loaded is not None and state(loaded) == state(user)

        loaded.update_role(UserRole.read_only())
        loaded.update_password(PasswordHash("pbkdf2_sha256$2$salt$other"))
        loaded.record_login()
        await save(database, loaded)
        again = await load(database, user)
        assert again is not None and state(again) == state(loaded)

        async with database.session() as session:
            await SqlAlchemyUserRepository(session).delete(again)
            await session.commit()
        assert await load(database, user) is None

    run(database_url, scenario)


def test_lookup_and_uniqueness_ignore_letter_case(database_url: str) -> None:
    async def scenario(database: Database) -> None:
        name = uuid.uuid4().hex
        user = new_user(f"{name}@Example.com")
        await save(database, user)
        async with database.session() as session:
            repository = SqlAlchemyUserRepository(session)
            found = await repository.get_by_email(Email(f"{name.upper()}@EXAMPLE.COM"))
            assert found == user
            assert await repository.any_exists()
        with pytest.raises(EmailAlreadyRegisteredError):
            await save(database, new_user(f"{name.upper()}@example.com"))

    run(database_url, scenario)


def test_first_signup_lock_blocks_until_the_other_transaction_ends(database_url: str) -> None:
    async def scenario(database: Database) -> None:
        async with database.session() as first, database.session() as second:
            await SqlAlchemyUserRepository(first).lock_first_signup()
            waiting = asyncio.create_task(SqlAlchemyUserRepository(second).lock_first_signup())
            await asyncio.sleep(0.3)
            assert not waiting.done()
            await first.commit()
            await asyncio.wait_for(waiting, timeout=5)

    run(database_url, scenario)
