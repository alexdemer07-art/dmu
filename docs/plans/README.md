# Архив дизайнов Dmu

Здесь остались **дизайн-документы и разборы** принятых решений — зачем функция сделана
именно так. Это исторический архив, а не текущее описание системы: детали реализации и
ссылки на файлы внутри могли устареть.

Актуальная правда:
- [STATUS.md](../../STATUS.md) — короткий проверяемый статус;
- [HANDOFF.md](../../HANDOFF.md) — передача сессии и открытые петли;
- [TECH_DEBT.md](../../TECH_DEBT.md) — живой список долгов;
- [decisions.md](../../decisions.md) — журнал архитектурных решений (история + свежие);
- [README.md](../../README.md) и [core/README.md](../../core/README.md) — описание системы.

## Что оставлено

| Документ | О чём |
|---|---|
| [2026-12-01-dmu-listening-dashboard-design.md](2026-12-01-dmu-listening-dashboard-design.md) | дашборд владельца `/admin`, журнал `listens` 30 дней |
| [2026-12-01-in-app-update-design.md](2026-12-01-in-app-update-design.md) | обновление APK/десктопа из приложения |
| [2026-12-07-dmu-windows-desktop-app-adr.md](2026-12-07-dmu-windows-desktop-app-adr.md) | ADR Windows-десктопа на KMP |
| [2026-12-08-dmu-db-header-corruption-incident.md](2026-12-08-dmu-db-header-corruption-incident.md) | разбор инцидента с заголовком `dmu.db` |
| [2026-12-08-dmu-yandex-link-import-design.md](2026-12-08-dmu-yandex-link-import-design.md) | импорт плейлиста Яндекса по ссылке |
| [2026-12-08-liked-downloads-switch-design.md](2026-12-08-liked-downloads-switch-design.md) | переключатель «скачивать лайкнутые» |
| [2026-12-19-dmu-search-rework-design.md](2026-12-19-dmu-search-rework-design.md) | поиск: треки + артисты, транслит |
| [2026-12-19-home-library-wave-design.md](2026-12-19-home-library-wave-design.md) | личная библиотека, Главная, Волна, удаление «Микса дня» |
| [2026-12-19-wave-genres-design.md](2026-12-19-wave-genres-design.md) | волна от жанров |
| [2026-12-20-dislike-queue-design.md](2026-12-20-dislike-queue-design.md) | дизлайк: убрать из очереди и шафла |
| [2026-12-20-track-dedup-design.md](2026-12-20-track-dedup-design.md) | дедупликация треков, канонические id, тринарные лайки |
| [2026-12-21-track-genres-design.md](2026-12-21-track-genres-design.md) | жанры по трекам, поджанры, discovery YouTube |
| [2026-12-22-dmu-listening-stats-design.md](2026-12-22-dmu-listening-stats-design.md) | личная статистика прослушивания: `stats_daily`, `/api/stats/me`, экран в клиентах |
| [2026-12-22-dmu-podcasts-design.md](2026-12-22-dmu-podcasts-design.md) | подкасты: каталог Apple Podcasts, RSS-выпуски, избранное-подписка, прогресс, плеер Android/Windows |

## Что удалено

- **2026-12-21:** все `*-tasks.md` (исполненные чеклисты-черновики — дублируют дизайны,
  команды и статусы в них устарели); `2026-12-01-recommendations-{design,tasks}.md`
  (первая версия волны, заменена волной от жанров); `2026-11-21-dmu-autonomous-source-design.md`
  и `2026-11-21-acceptance-checklist.md` (этапы 2–6 не начаты, этап 1 давно переписан);
  `2026-12-01-dmu-v2-device-architecture-design.md` (device-центричная P2P-архитектура —
  не реализована и отменена решением 24). Также ранее удалены архивные `plan.md`,
  `TASKS.md`, `questions.md`, `tempus-contract.md`, `docs/TECH_DEBT.md`.

**P2P/WebRTC и ПК-воркер удалены 2026-12-21 (решение 24):** старые дизайны, где
упоминаются воркер, туннели или `source_meta` от воркера, — исторические. Актуальный
путь звука: сервер сам резолвит HitMo/YouTube и отдаёт поток (`core/app/sources.py`,
`core/app/routes/player.py`, `core/app/routes/media.py`); БД — миграция v14.
