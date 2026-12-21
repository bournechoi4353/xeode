"""Token storage. Tokens go to the OS credential store or nowhere."""
from __future__ import annotations

import json
import sys
from typing import Protocol

SERVICE = "xeode"


class CredentialStore(Protocol):
    def get(self, name: str) -> dict | None: ...
    def set(self, name: str, value: dict) -> None: ...
    def delete(self, name: str) -> None: ...


class KeychainStore:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise SystemExit("xeode only stores tokens in macOS Keychain for now.")
        # Name the backend so keyring can never fall back to a plaintext file.
        from keyring.backends.macOS import Keyring

        self._ring = Keyring()

    def get(self, name: str) -> dict | None:
        raw = self._ring.get_password(SERVICE, name)
        return json.loads(raw) if raw else None

    def set(self, name: str, value: dict) -> None:
        self._ring.set_password(SERVICE, name, json.dumps(value))

    def delete(self, name: str) -> None:
        if self._ring.get_password(SERVICE, name) is not None:
            self._ring.delete_password(SERVICE, name)


class MemoryStore:
    """For tests."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, name: str) -> dict | None:
        raw = self.data.get(name)
        return json.loads(raw) if raw else None

    def set(self, name: str, value: dict) -> None:
        self.data[name] = json.dumps(value)

    def delete(self, name: str) -> None:
        self.data.pop(name, None)
