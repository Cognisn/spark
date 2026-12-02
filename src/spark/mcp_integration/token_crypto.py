"""Sealing per-user MCP OAuth tokens for the database (AES-256-GCM).

A server whose sign-in mode is ``per_user`` keeps each person's token set in the
database (:mod:`spark.database.mcp_tokens`), never in konfig's secrets store, which
on AWS is one secret of at most 64 KB. Each row is sealed here:

* **The data key** is 32 random bytes in konfig's secrets store, under
  :func:`key_name` (``mcp_token_key_<key id>``), and :data:`CURRENT_KEY` names the key
  new seals use. It is made on first use. Two processes making it at the same moment
  each store their own key before naming it current, so whichever key a row names is
  in the store. A key is never overwritten: a new one has a new id.
* **The seal** is AES-256-GCM with a random 96-bit nonce for every write. The
  associated data binds the server, the user guid and the key id
  (``spark.mcp.tokens/1|<server>|<user guid>|<key id>``), so a row copied to another
  user or server, or given another key id, does not open.
* **Rotation**: :meth:`TokenKeys.rotate` makes a new key current; rows are sealed
  again with it when next written, or all at once by
  :func:`spark.mcp_integration.user_tokens.rekey`; :meth:`TokenKeys.retire` removes an
  old key once no row names it.

No token, key or nonce is ever logged, and :class:`TokenSealError` carries no value
and no cause. Every call here blocks on the secrets store: async code runs it in a
worker thread.
"""

from __future__ import annotations

import base64
import binascii
import json
import secrets
import threading
from typing import Any, Final, NamedTuple, Protocol

from conduit.core.backends import TokenSet
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

__all__ = [
    "CURRENT_KEY",
    "KEY_PREFIX",
    "Sealed",
    "TokenKeys",
    "TokenSealError",
    "key_name",
]

#: The secrets-store entry naming the key new seals use.
CURRENT_KEY: Final = "mcp_token_key_current"
#: Every data key's secrets-store name starts with this.
KEY_PREFIX: Final = "mcp_token_key_"
_FORMAT: Final = "spark.mcp.tokens/1"
_TEXT_FORMAT: Final = "spark.mcp.sign-in/1"
_KEY_BYTES: Final = 32
_NONCE_BYTES: Final = 12


class SecretsLike(Protocol):
    def get(self, key: str) -> str | None: ...

    def set(self, key: str, value: str) -> None: ...

    def delete(self, key: str) -> None: ...


class TokenSealError(RuntimeError):
    """A sealed value could not be opened or made. Names no value."""


class Sealed(NamedTuple):
    """A sealed token set as a row keeps it (base64 text)."""

    key_id: str
    nonce: str
    ciphertext: str

    def __repr__(self) -> str:
        return f"Sealed(key_id={self.key_id!r})"


def key_name(key_id: str) -> str:
    """The secrets-store name of data key ``key_id``."""
    if not key_id or not key_id.isalnum() or key_id == "current":
        raise TokenSealError("not a key id")
    return f"{KEY_PREFIX}{key_id}"


def _aad(server: str, user_guid: str, key_id: str) -> bytes:
    return f"{_FORMAT}|{server}|{user_guid}|{key_id}".encode()


def _fail(message: str) -> TokenSealError:
    error = TokenSealError(message)
    error.__suppress_context__ = True
    return error


class TokenKeys:
    """The data keys in one secrets store (one object per process is enough)."""

    def __init__(self, store: SecretsLike) -> None:
        self._store = store
        self._keys: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return "TokenKeys(<secrets store>)"

    # -- Keys ---------------------------------------------------------------------------

    def _load(self, key_id: str) -> bytes | None:
        with self._lock:
            held = self._keys.get(key_id)
        if held is not None:
            return held
        try:
            raw = self._store.get(key_name(key_id))
        except TokenSealError:
            return None
        if not raw:
            return None
        try:
            key = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return None
        if len(key) != _KEY_BYTES:
            return None
        with self._lock:
            self._keys[key_id] = key
        return key

    def _make(self) -> str:
        key_id = secrets.token_hex(8)
        key = AESGCM.generate_key(bit_length=_KEY_BYTES * 8)
        self._store.set(key_name(key_id), base64.b64encode(key).decode())
        with self._lock:
            self._keys[key_id] = key
        return key_id

    def current(self) -> tuple[str, bytes]:
        """The key new seals use: made, stored and named current on first use."""
        key_id = self._store.get(CURRENT_KEY)
        key = self._load(key_id) if key_id else None
        if key_id and key is not None:
            return key_id, key
        made = self._make()
        self._store.set(CURRENT_KEY, made)
        # Another process may have named its own key meanwhile: use whichever is named.
        named = self._store.get(CURRENT_KEY) or made
        key = self._load(named)
        if key is None:
            raise _fail("the MCP token key could not be read")
        return named, key

    def rotate(self) -> str:
        """Make a new key current; the old ones still open what they sealed."""
        made = self._make()
        self._store.set(CURRENT_KEY, made)
        return made

    def retire(self, key_id: str) -> None:
        """Remove key ``key_id`` (the caller has checked that no row names it)."""
        if self._store.get(CURRENT_KEY) == key_id:
            raise ValueError("the current key cannot be retired")
        self._store.delete(key_name(key_id))
        with self._lock:
            self._keys.pop(key_id, None)

    def current_id(self) -> str | None:
        """The current key's id, or ``None`` before the first seal."""
        return self._store.get(CURRENT_KEY) or None

    # -- Token sets ---------------------------------------------------------------------

    def seal(self, server: str, user_guid: str, tokens: TokenSet) -> Sealed:
        """``tokens`` sealed for ``server`` and ``user_guid`` with the current key."""
        key_id, key = self.current()
        nonce = secrets.token_bytes(_NONCE_BYTES)
        plain = json.dumps(tokens.to_storage(), ensure_ascii=False).encode()
        sealed = AESGCM(key).encrypt(nonce, plain, _aad(server, user_guid, key_id))
        return Sealed(key_id, base64.b64encode(nonce).decode(), base64.b64encode(sealed).decode())

    def open(self, server: str, user_guid: str, sealed: Sealed) -> TokenSet:
        """The token set ``sealed`` holds, if it was sealed for ``server`` and ``user_guid``."""
        try:
            key = self._load(sealed.key_id)
        except Exception:  # noqa: BLE001 - a store that cannot be read opens nothing
            key = None
        if key is None:
            raise _fail("the MCP token key is not available")
        plain = self._decrypt(
            key, sealed.nonce, sealed.ciphertext, _aad(server, user_guid, sealed.key_id)
        )
        tokens: TokenSet | None = None
        try:
            tokens = TokenSet.from_storage(json.loads(plain))
        except (ValueError, TypeError):
            tokens = None  # the decoder's message would repeat the values
        if tokens is None:
            raise _fail("a sealed MCP token set is not readable")
        return tokens

    @staticmethod
    def _decrypt(key: bytes, nonce: str, ciphertext: str, aad: bytes) -> bytes:
        plain: bytes | None = None
        try:
            raw_nonce = base64.b64decode(nonce, validate=True)
            raw = base64.b64decode(ciphertext, validate=True)
            if len(raw_nonce) == _NONCE_BYTES:
                plain = AESGCM(key).decrypt(raw_nonce, raw, aad)
        except (InvalidTag, binascii.Error, ValueError):
            plain = None
        if plain is None:
            raise _fail("a sealed MCP token set does not open here")
        return plain

    # -- A callback address on its way to another replica -------------------------------

    def seal_text(self, binding: str, text: str) -> str:
        """``text`` sealed for the pending sign-in ``binding`` names (one string)."""
        key_id, key = self.current()
        nonce = secrets.token_bytes(_NONCE_BYTES)
        aad = f"{_TEXT_FORMAT}|{binding}|{key_id}".encode()
        sealed = AESGCM(key).encrypt(nonce, text.encode(), aad)
        payload: dict[str, Any] = {
            "k": key_id,
            "n": base64.b64encode(nonce).decode(),
            "c": base64.b64encode(sealed).decode(),
        }
        return json.dumps(payload)

    def open_text(self, binding: str, sealed: str) -> str:
        """The text :meth:`seal_text` sealed for ``binding``."""
        try:
            payload = json.loads(sealed)
            key_id, nonce, ciphertext = (
                str(payload["k"]),
                str(payload["n"]),
                str(payload["c"]),
            )
        except (ValueError, TypeError, KeyError):
            raise _fail("a sealed callback is not readable") from None
        key = self._load(key_id)
        if key is None:
            raise _fail("the MCP token key is not available")
        aad = f"{_TEXT_FORMAT}|{binding}|{key_id}".encode()
        return self._decrypt(key, nonce, ciphertext, aad).decode()
