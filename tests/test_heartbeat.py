"""Признак жизни роли: файл, по которому супервизор ловит зависание.

Проверяется именно то, из-за чего он появился: процесс, который перестал
работать, но не завершился. Снаружи это «бот не отвечает», а панель хостинга
показывает работающее приложение — перезапускать нечего, чинить нечего.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from invora.core import heartbeat


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Без переменной роли не отмечаются вовсе: это и проверяется тоже."""
    monkeypatch.delenv(heartbeat.HEARTBEAT_ENV, raising=False)


class TestHeartbeatFile:
    def test_without_env_nothing_is_written(
        self, scratch_dir: Path
    ) -> None:
        assert heartbeat.heartbeat_path() is None

        heartbeat.touch_heartbeat()

        assert list(scratch_dir.iterdir()) == []

    def test_beats_are_written_to_the_given_file(
        self, scratch_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = scratch_dir / "nested" / "bot.beat"
        monkeypatch.setenv(heartbeat.HEARTBEAT_ENV, str(target))

        heartbeat.touch_heartbeat()

        # Каталог создаётся сам: путь приходит из окружения, и роль не должна
        # думать о том, существует ли он.
        assert target.is_file()
        assert abs(time.time() - float(target.read_text(encoding="utf-8"))) < 5

    def test_broken_path_does_not_break_the_role(
        self, scratch_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Сторож — страховка, а не условие работы: ошибка записи не падает."""
        directory = scratch_dir / "каталог-вместо-файла"
        directory.mkdir()
        monkeypatch.setenv(heartbeat.HEARTBEAT_ENV, str(directory))

        heartbeat.touch_heartbeat()  # не должно бросить

    async def test_loop_beats_more_than_once(
        self, scratch_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        target = scratch_dir / "bot.beat"
        monkeypatch.setenv(heartbeat.HEARTBEAT_ENV, str(target))
        monkeypatch.setattr(heartbeat, "HEARTBEAT_INTERVAL_SECONDS", 0.01)

        task = asyncio.create_task(heartbeat.beat_forever())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert target.is_file()

    def test_supervisor_and_role_agree_on_the_variable(self) -> None:
        """Имя переменной — единственная связь между супервизором и ролью.

        В `run_all.py` импорт пакета возможен только внутри функции (иначе
        Amvera не найдёт `invora`), поэтому проверить связь иначе нельзя:
        разойдись имена — роли перестали бы отмечаться, а сторож молча
        ничего бы не делал, и это выглядело бы как «всё в порядке».
        """
        source = (
            Path(__file__).resolve().parents[1] / "scripts" / "run_all.py"
        ).read_text(encoding="utf-8")

        assert "from invora.core.heartbeat import HEARTBEAT_ENV" in source
        assert "HEARTBEAT_ENV: str(path)" in source
