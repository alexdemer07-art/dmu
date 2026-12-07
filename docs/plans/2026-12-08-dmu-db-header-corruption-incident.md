# Инцидент: повреждён заголовок `dmu.db` (2026-12-08)

## Что случилось

2026-12-08 утром `music.demerdxbx.ru` отдавал `code 0 "Internal error, see server log"`
на **все** аутентифицированные `/rest/*` (каталог, поиск, волна, лайки, стрим). Веб и
десктоп-клиент показывали «Internal error».

## Причина

`dmu.db` был повреждён: в заголовок SQLite (offset 5) попали **24 байта TLS-записи**
(`17 03 03 00 13` + 19 байт payload). Заголовок перестал быть валидным → `sqlite3`:
`file is not a database` (`app/db.py:792`), и падал каждый `require_auth`.

Размер файла — ровно `2193 × 4096` байт, тело страницы 1 совпадало с бэкапом байт-в-байт,
счётчик страниц (`00 08 91`) и `user_version=9` тоже целы — то есть побит был **только
заголовок**, данные не тронуты.

В журнале `dmu-core` около момента порчи (Dec 07 ~21:05–21:09):

```
hitmo https://ru.hitmoz.org не ответил: [SSL: WRONG_VERSION_NUMBER] wrong version number
hitmo https://ru.hitmoz.org не ответил: [SSL: DECRYPTION_FAILED_OR_BAD_RECORD_MAC] ...
hitmo https://ru.hitmoz.org не ответил: [Errno 9] Bad file descriptor
yt-dlp не вернул ни одного https-адреса
```

Совокупность (`WRONG_VERSION_NUMBER` + `BAD_RECORD_MAC` + `Bad file descriptor` + TLS-байты
в файле БД) указывает на **порчу/переиспользование file descriptor'ов при резолве
источника**: TLS-поток по ошибке писал в дескриптор, который к тому моменту принадлежал
`dmu.db`. Это баг серверного кода (`core/app/sources.py`, жизненный цикл `httpx`-клиента),
а не клиента.

## Как починено

1. Повреждённый файл сохранён: `data/dmu.db.corrupt-20261208` (для разбора).
2. На копии восстановлены 24 байта заголовка (offset 5..28): `"e format 3\0"`, page_size
   `0x1000`, форматы `2/2`, `0x40/0x20/0x20`, change_counter, старший байт счётчика страниц.
3. Проверка: `PRAGMA integrity_check = ok`, `user_version = 9`.
4. Живая БД заменена восстановленной (сервис остановлен/запущен), `dmu-core` — active.

## Целостность данных

Потеряно **0**. На восстановленной БД: users 3, tracks 1058, **likes 294**, plays 50,
listens 10, peers 1. Проверено вживую: `getArtists` 681, `getAlbumList2` 20, `search3` 5,
`getStarred2` 294, `getSimilarSongs2` 5, `stream` `206 audio/mp4`.

## Что осталось (профилактика)

- [ ] Разобрать жизненный цикл HTTP-клиента в `core/app/sources.py` и резолв
      HitMo/yt-dlp: почему TLS-запись уходит в чужой fd. Корневой баг, может повториться.
- [ ] Периодический бэкап `dmu.db` (cron: `sqlite3 data/dmu.db ".backup ..."` раз в час,
      ротация) — сейчас бэкапов свежее 2026-12-02 нет.
- [ ] Алерт по `file is not a database` / `Bad file descriptor` в журнале.
- Паттерн «заголовок побит, страницы целы» — спасаемый: править только байты заголовка,
      не подменять БД бэкапом (иначе теряются дни listens/plays/likes).
