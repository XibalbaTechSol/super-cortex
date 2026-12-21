"""MongoDB connection settings, resolved from the environment like every
other Super-Cortex config."""

from __future__ import annotations

import os
from typing import Any

from pydantic import BaseModel, Field

DEFAULT_DATABASE = "super_cortex"


class MongoConfig(BaseModel):
    """Connection settings. The URI is required at use time, not import time."""

    uri: str = Field(default_factory=lambda: os.getenv("MONGODB_URI", "").strip())
    database: str = Field(
        default_factory=lambda: os.getenv("MONGODB_DB_NAME", DEFAULT_DATABASE).strip() or DEFAULT_DATABASE
    )
    app_name: str = Field(default_factory=lambda: os.getenv("MONGODB_APP_NAME", "super-cortex"))
    server_selection_timeout_ms: int = Field(
        default_factory=lambda: int(os.getenv("MONGODB_SERVER_SELECTION_TIMEOUT_MS", "8000"))
    )
    connect_timeout_ms: int = Field(
        default_factory=lambda: int(os.getenv("MONGODB_CONNECT_TIMEOUT_MS", "8000"))
    )

    def require_uri(self) -> str:
        if not self.uri:
            raise ValueError("MONGODB_URI is required for MongoDB storage")
        return self.uri

    def client(self, **kwargs: Any):
        """Build a client. Imported lazily so the package stays importable
        without a driver in pure-local installs."""
        from pymongo import MongoClient

        options = {
            "serverSelectionTimeoutMS": self.server_selection_timeout_ms,
            "connectTimeoutMS": self.connect_timeout_ms,
            "appname": self.app_name,
        }
        options.update(kwargs)
        return MongoClient(self.require_uri(), **options)

    def database_handle(self, client: Any) -> Any:
        """Return the configured database from a caller-owned client."""
        return client[self.database]
