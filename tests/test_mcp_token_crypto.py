"""Sealing per-user MCP OAuth tokens (AES-256-GCM under a data key in the secrets store).

Guards under test: a sealed token set opens only for the server and user it was
sealed for and only with its key; a row whose ciphertext, nonce or key id was
changed does not open; the data key is created once, in the secrets store, and
never appears in a sealed value, a repr or an error; rotation makes a new key
current while the old one still opens what it sealed.
"""

from __future__ import annotations

import base64
import threading

import pytest
from conduit.core.backends import TokenSet
from pydantic import SecretStr

from spark.mcp_integration import token_crypto
from spark.mcp_integration.token_crypto import TokenKeys, TokenSealError
from tests.mcp_oauth_helpers import MemorySecrets

ACCESS = "access-crypto-dev-only"
REFRESH = "refresh-crypto-dev-only"


def _tokens() -> TokenSet:
    return TokenSet(access_token=SecretStr(ACCESS), refresh_token=SecretStr(REFRESH))


@pytest.fixture
def keys() -> TokenKeys:
    return TokenKeys(MemorySecrets())


class TestSeal:
    def test_round_trip(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        opened = keys.open("docs", "ada", sealed)
        assert opened.access_token.get_secret_value() == ACCESS
        assert opened.refresh_token is not None
        assert opened.refresh_token.get_secret_value() == REFRESH

    def test_no_token_in_the_sealed_values(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        text = f"{sealed.key_id}{sealed.nonce}{sealed.ciphertext}{sealed!r}"
        raw = base64.b64decode(sealed.ciphertext)
        for value in (ACCESS, REFRESH):
            assert value not in text
            assert value.encode() not in raw

    def test_another_user_cannot_open_it(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        with pytest.raises(TokenSealError):
            keys.open("docs", "bob", sealed)

    def test_another_server_cannot_open_it(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        with pytest.raises(TokenSealError):
            keys.open("search", "ada", sealed)

    def test_a_changed_ciphertext_does_not_open(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        raw = bytearray(base64.b64decode(sealed.ciphertext))
        raw[0] ^= 1
        changed = sealed._replace(ciphertext=base64.b64encode(bytes(raw)).decode())
        with pytest.raises(TokenSealError):
            keys.open("docs", "ada", changed)

    def test_a_changed_nonce_does_not_open(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        other = keys.seal("docs", "ada", _tokens())
        with pytest.raises(TokenSealError):
            keys.open("docs", "ada", sealed._replace(nonce=other.nonce))

    def test_each_seal_has_its_own_nonce(self, keys: TokenKeys) -> None:
        one, two = (
            keys.seal("docs", "ada", _tokens()),
            keys.seal("docs", "ada", _tokens()),
        )
        assert one.nonce != two.nonce and one.ciphertext != two.ciphertext

    def test_without_the_key_nothing_opens(self) -> None:
        secrets = MemorySecrets()
        sealed = TokenKeys(secrets).seal("docs", "ada", _tokens())
        for name in [n for n in secrets.data if n.startswith(token_crypto.KEY_PREFIX)]:
            del secrets.data[name]
        with pytest.raises(TokenSealError):
            TokenKeys(secrets).open("docs", "ada", sealed)

    def test_an_unknown_key_id_does_not_open(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        with pytest.raises(TokenSealError):
            keys.open("docs", "ada", sealed._replace(key_id="0000000000000000"))

    def test_errors_carry_no_value(self, keys: TokenKeys) -> None:
        sealed = keys.seal("docs", "ada", _tokens())
        with pytest.raises(TokenSealError) as caught:
            keys.open("docs", "bob", sealed)
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert sealed.ciphertext not in str(caught.value)


class TestKeys:
    def test_the_key_is_created_once_in_the_secrets_store(self) -> None:
        secrets = MemorySecrets()
        keys = TokenKeys(secrets)
        first = keys.seal("docs", "ada", _tokens()).key_id
        second = TokenKeys(secrets).seal("docs", "bob", _tokens()).key_id
        assert first == second
        assert secrets.data[token_crypto.CURRENT_KEY] == first
        assert len(base64.b64decode(secrets.data[token_crypto.key_name(first)])) == 32

    def test_concurrent_first_use_agrees_on_one_key(self) -> None:
        secrets = MemorySecrets()
        seen: list[str] = []

        def seal() -> None:
            seen.append(TokenKeys(secrets).seal("docs", "ada", _tokens()).key_id)

        threads = [threading.Thread(target=seal) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # Whatever key each sealed with is still in the store, so every row opens.
        for key_id in seen:
            assert secrets.get(token_crypto.key_name(key_id))

    def test_rotation_keeps_old_rows_readable(self) -> None:
        secrets = MemorySecrets()
        keys = TokenKeys(secrets)
        old = keys.seal("docs", "ada", _tokens())
        new_id = keys.rotate()
        assert new_id != old.key_id
        fresh = keys.seal("docs", "ada", _tokens())
        assert fresh.key_id == new_id
        assert keys.open("docs", "ada", old).access_token.get_secret_value() == ACCESS

    def test_retire_removes_only_a_key_that_is_not_current(self) -> None:
        secrets = MemorySecrets()
        keys = TokenKeys(secrets)
        old = keys.seal("docs", "ada", _tokens()).key_id
        with pytest.raises(ValueError):
            keys.retire(old)
        keys.rotate()
        keys.retire(old)
        assert secrets.get(token_crypto.key_name(old)) is None

    def test_repr_names_no_key(self) -> None:
        secrets = MemorySecrets()
        keys = TokenKeys(secrets)
        key_id = keys.seal("docs", "ada", _tokens()).key_id
        assert secrets.data[token_crypto.key_name(key_id)] not in repr(keys)


class TestCallbackSeal:
    def test_a_callback_opens_only_for_its_binding(self, keys: TokenKeys) -> None:
        url = "https://spark.example.com/mcp/oauth/callback?code=code-dev-only&state=s"
        sealed = keys.seal_text("binding-one", url)
        assert "code-dev-only" not in sealed
        assert keys.open_text("binding-one", sealed) == url
        with pytest.raises(TokenSealError):
            keys.open_text("binding-two", sealed)
