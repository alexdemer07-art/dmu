"""Кому виден узел сети и его файлы.

`peers.share_scope` — это решение владельца узла, а не сервера: он один знает,
что у него в библиотеке. Значения:

* `users` (дефолт) — видят все аутентифицированные пользователи сервиса;
* `all` / `public` — то же самое в другой записи: наружу сервис всё равно
  закрыт авторизацией, поэтому «всем» здесь значит «всем своим»;
* `private` / `self` / `none` — только владелец узла;
* `liked` — задел на «раздаю только лайкнутое»; пока не реализовано и ведёт
  себя как `private`, а не как «видно всем»: неизвестное значение должно
  закрывать доступ, а не открывать.

Одно правило на всех: свой узел виден всегда, чужой — по `share_scope`. Логика
лежит в одном месте, потому что её спрашивают три разных ответа (`availability`,
`/api/network/{hash}/peers`, счётчики `stats`), и разъехавшиеся копии означали бы
утечку через тот запрос, который забыли поправить.
"""

from __future__ import annotations

# Скоупы, которые открывают узел другим пользователям сервиса.
PUBLIC_SCOPES: tuple[str, ...] = ("users", "all", "public")


def peer_visible(scope: str | None, owner_id: str, viewer_id: str) -> bool:
    """Виден ли узел `owner_id` со скоупом `scope` пользователю `viewer_id`."""
    if owner_id == viewer_id:
        return True
    return (scope or "users") in PUBLIC_SCOPES


def visible_peer_condition(viewer_id: str, alias: str = "p") -> tuple[str, tuple[str, ...]]:
    """SQL-условие «этот узел мне виден» и параметры к нему.

    Параметры идут в том же порядке, что и `?` в строке условия.
    """
    placeholders = ",".join("?" * len(PUBLIC_SCOPES))
    condition = f"({alias}.user_id = ? OR {alias}.share_scope IN ({placeholders}))"
    return condition, (viewer_id, *PUBLIC_SCOPES)


__all__ = ["PUBLIC_SCOPES", "peer_visible", "visible_peer_condition"]
