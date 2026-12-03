"""A second bootstrap checks the mail the deployment locked, not what is stored (Q139).

A managed deployment locks ``mail.transport`` (``ses_role``) and ``mail.ses.*`` while
its start-up settings also name an SMTP host and username. The first bootstrap
stores only the unlocked keys, so the database holds an SMTP host and no transport.
Every later bootstrap must still take the locked keys from the start-up settings, as
the accessor does, and so check the SES transport rather than the SMTP rules. An
unlocked deployment behaves as before. On SQLite and PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from spark.bootstrap import run
from spark.bootstrap import settings as bs
from spark.identity import audit
from spark.instance_settings import locks, repository
from tests.test_bootstrap_settings import _complete, _konfig, _ses
from tests.test_identity_runtime import Konfig
from tests.test_instance_settings_web import MemorySecrets

SES_KEYS = (
    "mail.transport",
    "mail.ses.role_arn",
    "mail.ses.region",
    "mail.ses.sender_address",
    "mail.ses.instance_id",
)
SECRETS = {"mail_ses_external_id": "external-dev-only"}


@pytest.fixture(autouse=True)
def quiet_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    async def emit(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(audit, "emit", emit)


@pytest.fixture
def ses_locked() -> Iterator[None]:
    locks.configure(SES_KEYS)
    try:
        yield
    finally:
        locks.reset()


def _managed() -> Konfig:
    """Locked SES settings, with an SMTP host and username that are not locked."""
    return _konfig(**_ses(mail__smtp__host="smtp.example.com", mail__smtp__username="mailer"))


async def _bootstrap(db: Any, settings: Konfig, secrets: MemorySecrets) -> bs.BootstrapSettings:
    """What ``run.run`` does with the mail values: collect, then store the seed."""
    stored = await repository.load_instance(db)
    stored_mail = {k: v for k, v in stored.items() if k.startswith("mail.")}
    found = bs.collect(settings, secrets, owner_url=OWNER, stored_mail=stored_mail, environ={})
    await run._seed_mail(db, settings, found.mail_seed)
    return found


OWNER = "postgresql://spark:owner-password-dev-only@db.example.com:5432/spark"


class TestLockedTransport:
    async def test_a_second_bootstrap_checks_the_locked_ses_transport(
        self, spark_db: Any, ses_locked: None
    ) -> None:
        settings, secrets = _managed(), MemorySecrets(SECRETS)
        first = await _bootstrap(spark_db, settings, secrets)
        assert first.mail["mail.transport"] == "ses_role"
        second = await _bootstrap(spark_db, settings, secrets)
        assert second.mail["mail.transport"] == "ses_role"
        assert second.mail["mail.ses.instance_id"] == "acme01"
        assert second.mail_seed == {}

    async def test_the_locked_keys_are_never_stored(self, spark_db: Any, ses_locked: None) -> None:
        await _bootstrap(spark_db, _managed(), MemorySecrets(SECRETS))
        stored = await repository.load_instance(spark_db)
        assert not set(SES_KEYS) & set(stored)
        assert stored["mail.smtp.host"] == "smtp.example.com"

    async def test_a_second_bootstrap_still_refuses_a_bad_locked_secret(
        self, spark_db: Any, ses_locked: None
    ) -> None:
        settings = _managed()
        await _bootstrap(spark_db, settings, MemorySecrets(SECRETS))
        with pytest.raises(bs.BootstrapSettingsError) as caught:
            await _bootstrap(spark_db, settings, MemorySecrets({"mail_ses_external_id": "a b"}))
        assert any("mail_ses_external_id" in p for p in caught.value.problems)
        assert not any("mail.smtp.password" in p for p in caught.value.problems)

    async def test_a_locked_key_absent_from_start_up_is_its_default(
        self, spark_db: Any, ses_locked: None
    ) -> None:
        """The accessor reads a locked key from start-up only: an unset one is its default."""
        stored = {"mail.smtp.host": "smtp.example.com", "mail.smtp.sender_address": "a@example.com"}
        found = bs.collect(
            _konfig(**_complete()),
            MemorySecrets(),
            owner_url=OWNER,
            stored_mail=stored,
            environ={},
        )
        assert found.mail["mail.transport"] == "smtp"
        assert found.mail["mail.smtp.host"] == "smtp.example.com"


class TestUnlocked:
    async def test_smtp_only_is_checked_as_before_on_every_bootstrap(self, spark_db: Any) -> None:
        settings = _konfig(**_complete(mail__smtp__username="mailer"))
        secrets = MemorySecrets({"mail_smtp_password": "smtp-dev-only"})
        first = await _bootstrap(spark_db, settings, secrets)
        second = await _bootstrap(spark_db, settings, secrets)
        assert first.mail["mail.smtp.host"] == second.mail["mail.smtp.host"] == "smtp.example.com"
        assert second.mail_seed == {} and second.mail["mail.transport"] == "smtp"

    async def test_smtp_without_a_password_is_still_refused(self, spark_db: Any) -> None:
        settings = _konfig(**_complete(mail__smtp__username="mailer"))
        with pytest.raises(bs.BootstrapSettingsError) as caught:
            await _bootstrap(spark_db, settings, MemorySecrets())
        assert any("mail.smtp.password" in p for p in caught.value.problems)

    async def test_an_unlocked_start_up_ses_role_loses_to_a_stored_smtp_host(
        self, spark_db: Any
    ) -> None:
        stored = {
            "mail.smtp.host": "relay.example.org",
            "mail.smtp.sender_address": "a@example.org",
        }
        found = bs.collect(
            _konfig(**_ses()),
            MemorySecrets(SECRETS),
            owner_url=OWNER,
            stored_mail=stored,
            environ={},
        )
        assert found.mail["mail.transport"] == "smtp"
        assert found.mail["mail.smtp.host"] == "relay.example.org"
