"""Shares the API tests' throwaway PostgreSQL database."""

from tests.api.conftest import database_url

__all__ = ["database_url"]
