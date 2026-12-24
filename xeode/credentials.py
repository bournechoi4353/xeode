"""Token storage. Tokens go to the OS credential store or nowhere."""
from __future__ import annotations

import hashlib
import json
import sys
import time
from itertools import count
from typing import Protocol

SERVICE = "xeode"


class CredentialStore(Protocol):
    def get(self, name: str) -> dict | None: ...
    def set(self, name: str, value: dict) -> None: ...
    def delete(self, name: str) -> None: ...


def system_store() -> CredentialStore:
    """What this system keeps secrets in. The backend is named, so that keyring can never fall back to a plaintext file."""
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return KeychainStore(Keyring())
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        ring = WinVaultKeyring()
        ring.persist = "local machine"  # not with a profile that moves between computers
        return VaultStore(ring)
    raise SystemExit("xeode keeps your sign-in in the macOS Keychain or in Windows' Credential Manager, and this system has neither.")


class KeychainStore:
    def __init__(self, ring) -> None:
        self._ring = ring

    def get(self, name: str) -> dict | None:
        raw = self._ring.get_password(SERVICE, name)
        return json.loads(raw) if raw else None

    def set(self, name: str, value: dict) -> None:
        self._ring.set_password(SERVICE, name, json.dumps(value))

    def delete(self, name: str) -> None:
        if self._ring.get_password(SERVICE, name) is not None:
            self._ring.delete_password(SERVICE, name)


class VaultStore:
    """Windows' Credential Manager. An entry there holds 1,280 characters at most and a sign-in is longer, so it is kept in parts.

    A first entry says how many there are and which of two sets is in use. The other one is written before it is named there, so a
    crash or another window never sees half of a sign-in."""
    PART = 1200

    def __init__(self, ring) -> None:
        self._ring = ring

    def _get(self, *names: object) -> str | None:
        return self._ring.get_password(":".join(map(str, (SERVICE, *names))), SERVICE)

    def _set(self, text: str, *names: object) -> None:
        try:
            self._ring.set_password(":".join(map(str, (SERVICE, *names))), SERVICE, text)
        except Exception as e:  # the library has errors of its own for this
            raise ValueError(f"Windows' Credential Manager can't keep your sign-in ({getattr(e, 'strerror', None) or type(e).__name__}). "
                          "It needs a normal sign-in to Windows, not one over SSH.") from None

    def _drop(self, name: str, which: str, start: int = 0) -> None:
        for i in count(start):
            if self._get(name, which, i) is None:
                return
            self._ring.delete_password(f"{SERVICE}:{name}:{which}:{i}", SERVICE)

    def get(self, name: str) -> dict | None:
        for _ in range(20):
            if not (raw := self._get(name)):
                return None
            head = json.loads(raw)
            text = "".join(self._get(name, head["set"], i) or "" for i in range(head["parts"]))
            if hashlib.sha256(text.encode()).hexdigest() == head["sha256"]:
                return json.loads(text)
            time.sleep(0.05)  # another window has just written a new one
        return None

    def set(self, name: str, value: dict) -> None:
        text, old = json.dumps(value), json.loads(self._get(name) or "{}").get("set", "b")
        new, parts = "a" if old == "b" else "b", [text[i:i + self.PART] for i in range(0, len(text), self.PART)]
        for i, part in enumerate(parts):
            self._set(part, name, new, i)
        self._set(json.dumps({"set": new, "parts": len(parts), "sha256": hashlib.sha256(text.encode()).hexdigest()}), name)
        self._drop(name, old)
        self._drop(name, new, len(parts))

    def delete(self, name: str) -> None:
        if self._get(name) is not None:
            self._ring.delete_password(f"{SERVICE}:{name}", SERVICE)
        for which in "ab":
            self._drop(name, which)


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
