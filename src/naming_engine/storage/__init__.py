"""Storage adapters (SQLite default, Postgres schema-translation ready)."""

from .adapter import StorageAdapter, default_db_url
from .schema import metadata

__all__ = ["StorageAdapter", "default_db_url", "metadata"]
