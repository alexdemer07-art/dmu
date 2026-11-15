"""Настройки воркера. Всё из переменных окружения, без файлов конфигурации."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .hitmo import DEFAULT_MIRRORS
from .rtc import PEER_FETCH_LIMIT, PEER_PARALLEL


def _ffmpeg_dir() -> str | None:
    """Каталог с ffmpeg и ffprobe: сначала явная настройка, потом tools проекта, потом imageio."""
    if os.environ.get("DMU_FFMPEG_DIR"):
        return os.environ["DMU_FFMPEG_DIR"]

    project = Path(__file__).resolve().parent.parent / "tools" / "ffmpeg" / "bin"
    if (project / "ffmpeg.exe").is_file() or (project / "ffmpeg").is_file():
        return str(project)

    try:
        import imageio_ffmpeg

        # Внимание: у imageio-ffmpeg нет ffprobe, а yt-dlp требует оба бинаря.
        return str(Path(imageio_ffmpeg.get_ffmpeg_exe()).parent)
    except Exception:  # noqa: BLE001 — нет пакета, пусть yt-dlp ищет сам
        return None


@dataclass(frozen=True)
class WorkerSettings:
    vps_url: str
    user: str
    password: str
    library: Path
    state_dir: Path
    peer_name: str
    public_endpoint: str | None
    port: int
    poll_seconds: int
    ffmpeg_dir: str | None
    p2p: bool = True
    # Рой: сколько байт берём с одного пира и сколько соединений держим разом.
    peer_fetch_limit: int = PEER_FETCH_LIMIT
    peer_parallel: int = PEER_PARALLEL
    # Троттлинг отдачи: 0 — без лимита (ПК). На Android лимит экономит батарею.
    upload_limit_kbps: int = 0
    # Туннель узла на VPS: сервер маршрутизирует stream/download конкретному пиру.
    # None — узел туннель не заявляет, сервер работает по общей схеме.
    tunnel_url: str | None = None
    tunnel_port: int | None = None
    # Зеркала HitMo: второе подхватывает, когда первое отвалилось.
    hitmo_mirrors: tuple[str, ...] = DEFAULT_MIRRORS

    @property
    def index_path(self) -> Path:
        return self.state_dir / "index.json"


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_port(name: str) -> int | None:
    """Порт на VPS, занятый обратным туннелем. Пусто или 0 — туннель не заявлен.

    Ошибка в номере порта означает, что сервер будет стучаться в пустоту, поэтому
    такие значения не проглатываются молча, в отличие от _env_int.
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        port = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"{name}: ожидается число, получено {raw!r}") from exc
    if port == 0:
        return None
    if not 1024 <= port <= 65535:
        raise ValueError(f"{name}: порт {port} вне диапазона 1024-65535")
    return port


def _env_url(name: str) -> str | None:
    raw = (os.environ.get(name) or "").strip().rstrip("/")
    return raw or None


def _env_mirrors(name: str = "DMU_HITMO_MIRRORS") -> tuple[str, ...]:
    """Список зеркал HitMo через запятую. Пусто — берём встроенные.

    Схему можно не писать: `ru.hitmoz.org` понимается как `https://ru.hitmoz.org`.
    Порядок сохраняется — первым пробуется то, что указано первым.
    """
    raw = os.environ.get(name)
    if not raw or not raw.strip():
        return DEFAULT_MIRRORS

    mirrors: list[str] = []
    for part in raw.split(","):
        url = part.strip().rstrip("/")
        if not url:
            continue
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        mirrors.append(url)
    return tuple(mirrors) or DEFAULT_MIRRORS


DOTENV_PATH = Path(__file__).resolve().parent / ".env"


def _load_dotenv(path: Path) -> None:
    """Читает .env рядом с воркером, не перезаписывая уже заданное окружение.

    Без этого `copy worker\\.env.example worker\\.env` из README ничего не делает:
    load_settings смотрел только в os.environ. Секреты не логируются.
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


def load_settings() -> WorkerSettings:
    _load_dotenv(DOTENV_PATH)
    library = Path(os.environ.get("DMU_LIBRARY") or (Path.home() / "Music" / "DMU"))
    state_dir = Path(os.environ.get("DMU_WORKER_STATE") or (Path.home() / ".dmu"))
    return WorkerSettings(
        vps_url=os.environ.get("DMU_URL", "https://music.demerdxbx.ru"),
        user=os.environ.get("DMU_USER", "demer"),
        password=os.environ.get("DMU_PASSWORD", ""),
        library=library,
        state_dir=state_dir,
        peer_name=os.environ.get("DMU_PEER_NAME") or os.environ.get("COMPUTERNAME") or "pc",
        public_endpoint=os.environ.get("DMU_PUBLIC_ENDPOINT") or None,
        port=_env_int("DMU_WORKER_PORT", 8090, minimum=1),
        poll_seconds=_env_int("DMU_POLL_SECONDS", 20, minimum=1),
        ffmpeg_dir=_ffmpeg_dir(),
        p2p=_env_flag("DMU_P2P", True),
        peer_fetch_limit=_env_int("DMU_PEER_FETCH_LIMIT", PEER_FETCH_LIMIT),
        peer_parallel=_env_int("DMU_PEER_PARALLEL", PEER_PARALLEL, minimum=1),
        upload_limit_kbps=_env_int("DMU_UPLOAD_LIMIT_KBPS", 0),
        tunnel_url=_env_url("DMU_TUNNEL_URL"),
        tunnel_port=_env_port("DMU_TUNNEL_PORT"),
        hitmo_mirrors=_env_mirrors(),
    )
