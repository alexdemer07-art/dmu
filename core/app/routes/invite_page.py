"""Страница регистрации по инвайт-ссылке: `/invite/<code>`.

Cookie, `u`+`p` и Bearer здесь не нужны: человек ещё не пользователь, у него
только ссылка. Поэтому роут подключается без зависимости авторизации.

Код из пути в HTML **не подставляется**. Страница статическая, а код берётся
её же скриптом из `location.pathname`: так в разметку нечего инжектить, и нет
шаблонизатора, которого на 1 vCPU всё равно не хочется. Любой код получает одну
и ту же страницу — существование инвайта по ответу сервера не проверяется.

Маршрут регистрируется до монтирования `StaticFiles` на `/`, иначе статика
перехватила бы путь первой.
"""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse

from ..config import BASE_DIR

router = APIRouter()

INVITE_PAGE = BASE_DIR / "web" / "invite.html"

# Если страницу забыли положить рядом с сервисом, честно говорим об этом по-русски,
# а не отдаём 404: ссылку человек получил от владельца, и «не найдено» его только
# запутает.
FALLBACK_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>DMU — регистрация</title></head>
<body style="font:16px/1.5 sans-serif;padding:40px;max-width:560px;margin:0 auto">
<h1>Регистрация недоступна</h1>
<p>Страница регистрации не установлена на этом сервере. Скинь ссылку владельцу —
он заведёт аккаунт вручную.</p>
</body></html>
"""


@router.get("/invite/{code}")
def invite_page(code: str) -> object:
    """Отдаёт форму регистрации. Код из пути читает скрипт страницы."""
    if not INVITE_PAGE.is_file():
        return HTMLResponse(FALLBACK_HTML, status_code=200, media_type="text/html; charset=utf-8")
    return FileResponse(
        INVITE_PAGE,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


__all__ = ["INVITE_PAGE", "router"]
