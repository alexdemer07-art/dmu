"""Настройки dmu-core. Всё из переменных окружения, разумные значения по умолчанию."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .sources import DEFAULT_HITMO_CDN, DEFAULT_HITMO_MIRRORS

BASE_DIR = Path(__file__).resolve().parent.parent  # каталог core/


@dataclass(frozen=True)
class Settings:
    db_path: Path
    user: str
    password: str
    host: str
    port: int
    tunnel_url: str = "http://127.0.0.1:8090"
    peer_ttl_seconds: int = 180
    api_token: str | None = None
    covers_max_mb: int = 300
    # 32 байта в hex или base64. Нужен, чтобы хранить пароль Subsonic обратимо:
    # клиент присылает md5(пароль + соль), а не сам пароль.
    secret_key: str | None = None
    # Внешний адрес сервиса: нужен только для ссылок-приглашений, которые
    # печатает CLI. Внутри запросов он не используется — там хватает путей.
    public_url: str = "https://music.demerdxbx.ru"
    # Домены CDN, на которые HitMo редиректит mp3 (`DMU_HITMO_CDN`, через запятую).
    hitmo_cdn: tuple[str, ...] = DEFAULT_HITMO_CDN
    # Зеркала HitMo (`DMU_HITMO_MIRRORS`, через запятую). Пусто — дефолт: без
    # зеркал русские треки перестали бы находиться вовсе.
    hitmo_mirrors: tuple[str, ...] = DEFAULT_HITMO_MIRRORS
    # Регистрация без кода (DMU_OPEN_REGISTRATION). По умолчанию выключена:
    # сервер раздаёт чужие библиотеки, и открытая запись — первый кандидат на
    # абьюз. Включается одной переменной окружения, лимит попыток остаётся.
    open_registration: bool = False

    @property
    def covers_dir(self) -> Path:
        return self.db_path.parent / "covers"


DOTENV_PATH = BASE_DIR / ".env"


def _load_dotenv(path: Path) -> None:
    """Читает core/.env для локального запуска, не перезаписывая окружение.

    На VPS переменные приходят из systemd EnvironmentFile; локально — из файла,
    который создаётся из `.env.example`. Секреты не логируются.
    """
    if os.environ.get("DMU_DOTENV", "1").strip().lower() in ("0", "false", "no", "off"):
        return
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


def _csv(value: str | None, default: tuple[str, ...]) -> tuple[str, ...]:
    """`a, B,,c` → ('a', 'b', 'c'). Пусто или мусор — значения по умолчанию.

    Домены сравниваются без учёта регистра, поэтому нормализуем здесь, а не в
    каждом сравнении: одна опечатка в `.env` не должна пускать чужой хост.
    """
    items = tuple(
        part.strip().strip(".").lower() for part in (value or "").split(",") if part.strip()
    )
    return items or default


def load_settings() -> Settings:
    _load_dotenv(DOTENV_PATH)
    db_path = Path(os.environ.get("DMU_DB_PATH") or (BASE_DIR / "data" / "dmu.db"))
    return Settings(
        db_path=db_path,
        user=os.environ.get("DMU_USER", "demer"),
        password=os.environ.get("DMU_PASSWORD", "changeme"),
        host=os.environ.get("DMU_HOST", "127.0.0.1"),
        port=int(os.environ.get("DMU_PORT", "8080")),
        tunnel_url=os.environ.get("DMU_TUNNEL_URL", "http://127.0.0.1:8090"),
        peer_ttl_seconds=int(os.environ.get("DMU_PEER_TTL", "180")),
        api_token=os.environ.get("DMU_API_TOKEN") or None,
        secret_key=os.environ.get("DMU_SECRET_KEY") or None,
        public_url=os.environ.get("DMU_PUBLIC_URL", "https://music.demerdxbx.ru"),
        hitmo_cdn=_csv(os.environ.get("DMU_HITMO_CDN"), DEFAULT_HITMO_CDN),
        hitmo_mirrors=_csv(os.environ.get("DMU_HITMO_MIRRORS"), DEFAULT_HITMO_MIRRORS),
        open_registration=os.environ.get("DMU_OPEN_REGISTRATION", "0").strip().lower()
        in ("1", "true", "yes", "on"),
    )
