"""Утилиты восстановления проверены как код, а не как обещание.

ЗАЧЕМ. Инструкция внутри архива ссылается на `restore_dump.py` и
`decrypt_env.py`. Инструкция, которая ссылается на несуществующий или
неработающий инструмент, хуже отсутствия инструкции: в момент аварии человек
узнаёт, что восстановления нет. Поэтому скрипты проверяются здесь.
"""

from __future__ import annotations

import sys
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


class TestRestoreDump:
    def test_missing_file_is_refused(self, scratch_dir) -> None:
        import restore_dump

        code = restore_dump.main(
            [str(scratch_dir / "нет-такого.json"), "--dsn", "sqlite+aiosqlite://"]
        )

        assert code == 2

    def test_without_dsn_it_says_so(self, scratch_dir, monkeypatch) -> None:
        import restore_dump

        dump = scratch_dir / "dump.json"
        dump.write_text("{}", encoding="utf-8")
        monkeypatch.delenv("INVORA_DATABASE_URL", raising=False)

        assert restore_dump.main([str(dump)]) == 2


class TestDecryptEnv:
    def test_prints_all_variables_with_prefix(self, scratch_dir, monkeypatch, capsys) -> None:
        import decrypt_env
        from invora.services.backup import encrypt_env

        path = scratch_dir / "env.enc"
        path.write_text(
            encrypt_env(
                {"secret_key": "s", "telegram_bot_token": "1:a"}, passphrase="фраза"
            ),
            encoding="ascii",
        )
        monkeypatch.setattr(decrypt_env.getpass, "getpass", lambda prompt: "фраза")

        code = decrypt_env.main([str(path)])

        out = capsys.readouterr().out
        assert code == 0
        assert "INVORA_SECRET_KEY=s" in out
        assert "INVORA_TELEGRAM_BOT_TOKEN=1:a" in out
        assert "переменных расшифровано: 2" in out

    def test_wrong_phrase_fails_loudly(self, scratch_dir, monkeypatch, capsys) -> None:
        import decrypt_env
        from invora.services.backup import encrypt_env

        path = scratch_dir / "env.enc"
        path.write_text(
            encrypt_env({"secret_key": "s"}, passphrase="верная"), encoding="ascii"
        )
        monkeypatch.setattr(decrypt_env.getpass, "getpass", lambda prompt: "неверная")

        code = decrypt_env.main([str(path)])

        assert code == 1
        assert "не удалось" in capsys.readouterr().err

    def test_missing_file_is_refused(self, scratch_dir) -> None:
        import decrypt_env

        assert decrypt_env.main([str(scratch_dir / "нет.enc")]) == 2
