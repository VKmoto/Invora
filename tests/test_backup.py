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

    def test_all_settings_are_included(self) -> None:
        """В копию идёт ВСЁ, что нужно для восстановления.

        Раньше список был «только перечисленное», и живая копия дала
        11 переменных вместо 24. Забыть нужное дороже, чем положить лишнее:
        файл зашифрован.
        """
        settings = Settings(secret_key="к", log_level="debug")

        document = env_document(settings)

        assert document["log_level"] == "debug"
        assert "env" not in document, "признак окружения на новом сервере свой"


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
        assert {'dump.json', 'env.enc', 'RESTORE.md', 'СОСТАВ.txt'} <= names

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


class TestRunBackup:
    class Bot:
        def __init__(self, fail_document: bool = False, fail_nothing: bool = False) -> None:
            self.documents = 0
            self.messages: list[str] = []
            self.deleted: list[tuple[int, int]] = []
            self.fail_document = fail_document

        async def send_document(self, chat_id, document, caption=None):  # noqa: ANN001, ANN202, ARG002
            if self.fail_document:
                raise RuntimeError('бот закрыт')
            self.documents += 1

        async def send_message(self, chat_id, text):  # noqa: ANN001, ANN202
            self.messages.append(text)

        async def delete_message(self, chat_id, message_id):  # noqa: ANN001, ANN202
            self.deleted.append((chat_id, message_id))

    async def test_successful_backup_removes_previous(self, session_factory) -> None:
        from invora.core.config import Settings
        from invora.services.backup import run_backup

        bot = self.Bot()
        settings = Settings(secret_key='k', admin_telegram_ids=[900])

        state, summary = await run_backup(
            session_factory, settings, bot, previous=[(900, 41)]
        )

        assert bot.documents == 1
        assert (900, 41) in bot.deleted, 'прошлая копия не убрана'
        assert 'доставлена' in summary
        assert state == []

    async def test_failed_build_notifies_admin(self, session_factory) -> None:
        from invora.core.config import Settings
        from invora.services.backup import run_backup

        class Broken:
            def __call__(self):  # noqa: ANN202
                raise RuntimeError('база недоступна')

        bot = self.Bot()
        settings = Settings(secret_key='k', admin_telegram_ids=[900])

        _, summary = await run_backup(Broken(), settings, bot)

        assert 'не собрана' in summary
        assert bot.messages and 'НЕ сделана' in bot.messages[0]

    async def test_undelivered_backup_is_a_failure(self, session_factory) -> None:
        from invora.core.config import Settings
        from invora.services.backup import run_backup

        bot = self.Bot(fail_document=True)
        settings = Settings(secret_key='k', admin_telegram_ids=[900])

        _, summary = await run_backup(session_factory, settings, bot)

        assert 'не доставлена' in summary
        assert any('не доставлена' in text for text in bot.messages)


class TestState:
    def test_roundtrip(self, scratch_dir) -> None:
        from invora.services.backup import load_state, save_state, state_path

        path = state_path(str(scratch_dir))
        save_state(path, [(900, 41)])

        assert load_state(path) == [(900, 41)]

    def test_keeps_only_two(self, scratch_dir) -> None:
        """«Пару копий, не больше» — буквально."""
        from invora.services.backup import load_state, save_state, state_path

        path = state_path(str(scratch_dir))
        save_state(path, [(1, 1), (1, 2), (1, 3)])

        assert load_state(path) == [(1, 2), (1, 3)]

    def test_garbage_is_not_a_crash(self, scratch_dir) -> None:
        """Испорченный файл — пустая память, а не падение копии."""
        from invora.services.backup import load_state, state_path

        path = state_path(str(scratch_dir))
        path.write_text("не json", encoding="utf-8")

        assert load_state(path) == []

    def test_missing_file_is_empty(self, scratch_dir) -> None:
        from invora.services.backup import load_state, state_path

        assert load_state(state_path(str(scratch_dir))) == []


    async def test_archive_lists_row_counts(self, session_factory) -> None:
        """Опись показывает, что данные в копии есть, а не только что файл есть."""
        import io
        import zipfile

        from invora.core.config import Settings
        from invora.services.backup import build_backup

        _, payload = await build_backup(session_factory, Settings(secret_key='k'))

        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            content = archive.read('СОСТАВ.txt').decode('utf-8')
        assert 'Строк в таблицах' in content
