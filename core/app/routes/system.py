"""Служебные методы: ping, лицензия, расширения OpenSubsonic."""

from __future__ import annotations

from fastapi import APIRouter

from ..subsonic import API_VERSION, SERVER_VERSION, ok

router = APIRouter()


@router.get("/ping.view")
@router.get("/ping")
def ping() -> object:
    return ok()


@router.get("/getLicense.view")
@router.get("/getLicense")
def get_license() -> object:
    return ok({"license": {"valid": True}})


@router.get("/getOpenSubsonicExtensions.view")
@router.get("/getOpenSubsonicExtensions")
def get_extensions() -> object:
    # Пока пусто: Tempus это переживает, сторонние клиенты тоже.
    return ok({"openSubsonicExtensions": []})


@router.get("/getScanStatus.view")
@router.get("/getScanStatus")
def get_scan_status() -> object:
    return ok({"scanStatus": {"scanning": False, "count": 0}})


@router.get("/startScan.view")
@router.get("/startScan")
def start_scan() -> object:
    # Сканирования нет: каталог наполняется по запросам, сканировать нечего.
    return ok({"scanStatus": {"scanning": False, "count": 0}})


@router.get("/getServerVersion.view")
@router.get("/getServerVersion")
def server_version() -> object:
    return ok({"version": SERVER_VERSION, "apiVersion": API_VERSION})
