from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from tailnet_app_kit import contract
from tailnet_app_kit.request_guard import RequestGuard


@dataclass(frozen=True)
class Access:
    users: frozenset[str]
    hosts: frozenset[str]
    origins: frozenset[str]

    @classmethod
    def load(cls) -> Access:
        config = os.environ.get("NOVEL_NAME_REVIEW_CONFIG")
        values = tomllib.loads(Path(config).read_text()) if config else {}

        def entries(key: str, env: str) -> frozenset[str]:
            raw = os.environ.get(env)
            items = raw.split(",") if raw is not None else values.get(key, [])
            if not isinstance(items, list) or any(not isinstance(x, str) for x in items):
                raise ValueError(f"{key} must be a list of strings")
            return frozenset(x.strip() for x in items if x.strip())

        access = cls(
            entries("allowed_users", "NOVEL_NAME_REVIEW_USERS"),
            entries("allowed_hosts", "TAILNET_APP_ALLOWED_HOSTS"),
            entries("allowed_origins", "NOVEL_NAME_REVIEW_ORIGINS"),
        )
        for origin in access.origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or (access.hosts and parsed.netloc not in access.hosts)
                or parsed.path
                or parsed.query
                or parsed.fragment
                or parsed.username
            ):
                raise ValueError("allowed_origins must be exact origins of allowed_hosts")
        return access


class ReviewGuard(RequestGuard):
    def __init__(self, app: object, access: Access) -> None:
        super().__init__(app, allowed_hosts=access.hosts)
        self.access = access

    async def _refusal(self, scope) -> str | None:
        headers = dict(scope.get("headers", []))
        host = headers.get(b"host", b"").decode("latin-1")
        if host not in self.access.hosts:
            return "host is not allowed"
        mutation = scope.get("method", "GET") not in {"GET", "HEAD", "OPTIONS"}
        auth_probe = scope.get("path") in {"/api/answer", "/api/undo"}
        if mutation or auth_probe:
            login = headers.get(contract.IDENTITY_HEADER.lower().encode(), b"").decode("latin-1")
            if login not in self.access.users:
                return "tailnet login is not allowed"
            origin = headers.get(b"origin", b"").decode("latin-1")
            if origin not in self.access.origins or urlsplit(origin).netloc != host:
                return "same-origin Origin is required"
        return None
