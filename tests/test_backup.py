"""Резервная копия: дамп базы и шифрование переменных.

Проверяется то, без чего копия бесполезна: дамп читается обратно, переменные
шифруются и расшифровываются только своей фразой, а чужая фраза даёт ошибку,
а не мусор (иначе восстановление выяснит это уже на новом сервере).
"""

from __future__ import annotations

import json

import pytest

from invora.core.config import Settings
from invora.services.backup import (
    BackupError,
    decrypt_env,
    dump_tables,
    encrypt_env,
    env_document,
    render_dump,
)

PHRASE = "парольная фраза владельца"


class TestDump:
    async def test_dump_reads_tables_back(self, session_factory) -> None:
        from invora.db.models import Merchant

        session = session_factory()
        session.add(Merchant(telegram_id=999_111, title="Тест-копия"))
        await session.commit()
        session.close()

        data = await dump_tables(session_factory)

        assert "merchants" in data
        assert any(row["telegram_id"] == 999_111 for row in data["merchants"])

    async def test_dump_is_valid_json(self, session_factory) -> None:
        text = render_dump(await dump_tables(session_factory))

        parsed = json.loads(text)
        assert isinstance(parsed, dict)


class TestEnvDocument:
    def test_secret_fields_are_included(self) -> None:
        settings = Settings(secret_key="ключ", telegram_bot_token="123:abc")

        document = env_document(settings)

        assert document["secret_key"] == "ключ"
        assert document["telegram_bot_token"] == "123:abc"

    def test_lists_become_comma_separated(self) -> None:
        """Переменные — строки; список в окружении пишется через запятую."""
        settings = Settings(secret_key="к", admin_telegram_ids=[1, 2, 3])

        assert env_document(settings)["admin_telegram_ids"] == "1,2,3"

    def test_extra_fields_do_not_leak(self) -> None:
        """Не всё из настроек — секрет: лишнее в архив не тащим."""
        settings = Settings(secret_key="к", log_level="debug")

        document = env_document(settings)

        assert "log_level" not in document


class TestEncryption:
    def test_roundtrip(self) -> None:
        document = {"secret_key": "s", "database_url": "postgresql://…"}

        token = encrypt_env(document, passphrase=PHRASE)

        assert decrypt_env(token, passphrase=PHRASE) == document

    def test_token_does_not_contain_plaintext(self) -> None:
        token = encrypt_env({"secret_key": "очень-секретный-ключ"}, passphrase=PHRASE)

        assert "очень-секретный-ключ" not in token

    def test_wrong_phrase_is_an_error_not_garbage(self) -> None:
        token = encrypt_env({"secret_key": "s"}, passphrase=PHRASE)

        with pytest.raises(BackupError):
            decrypt_env(token, passphrase="другая фраза")

    def test_empty_phrase_is_refused(self) -> None:
        with pytest.raises(BackupError):
            encrypt_env({"secret_key": "s"}, passphrase="   ")


class TestArchive:
    async def test_archive_contains_everything(self, session_factory) -> None:
        import io
        import zipfile

        from invora.core.config import Settings
        from invora.services.backup import build_backup

        settings = Settings(secret_key='k', backup_passphrase=PHRASE)
        name, payload = await build_backup(session_factory, settings)

        assert name.startswith('invora-backup-') and name.endswith('.zip')
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = set(archive.namelist())
        assert {'dump.json', 'env.enc', 'RESTORE.md'} <= names

    async def test_env_file_decrypts_with_the_same_phrase(self, session_factory) -> None:
        import io
        import zipfile

        from invora.core.config import Settings
        from invora.services.backup import build_backup

        settings = Settings(secret_key='k', backup_passphrase=PHRASE, telegram_bot_token='1:a')
        _, payload = await build_backup(session_factory, settings)

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            token = archive.read('env.enc').decode('ascii')
        assert decrypt_env(token, passphrase=PHRASE)['telegram_bot_token'] == '1:a'

    async def test_without_passphrase_the_archive_says_so(self, session_factory) -> None:
        import io
        import zipfile

        from invora.core.config import Settings
        from invora.services.backup import build_backup

        _, payload = await build_backup(session_factory, Settings(secret_key='k'))

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = set(archive.namelist())
            note = archive.read('ПЕРЕМЕННЫХ-НЕТ.txt').decode('utf-8')
        assert 'env.enc' not in names
        assert 'INVORA_BACKUP_PASSPHRASE' in note

    async def test_delivery_counts_successful_sends(self) -> None:
        from invora.services.backup import send_backup

        class Bot:
            def __init__(self, fail: bool = False) -> None:
                self.sent: list[int] = []
                self.fail = fail

            async def send_document(self, chat_id, document, caption=None):  # noqa: ANN001, ANN202, ARG002
                if self.fail:
                    raise RuntimeError('бот закрыт')
                self.sent.append(chat_id)

        bot = Bot()
        assert await send_backup(bot, [1, 2], 'f.zip', b'x') == 2
        assert bot.sent == [1, 2]

    async def test_delivery_failure_is_not_silent(self) -> None:
        from invora.services.backup import send_backup

        class Bot:
            async def send_document(self, chat_id, document, caption=None):  # noqa: ANN001, ANN202, ARG002
                raise RuntimeError('бот закрыт')

        assert await send_backup(Bot(), [1], 'f.zip', b'x') == 0
