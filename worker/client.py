"""Клиент API VPS. Все запросы — с теми же параметрами, что Subsonic: u, p, v, c, f."""

from __future__ import annotations

import httpx

CLIENT_NAME = "dmu-worker"
API_VERSION = "1.15.0"


class VpsError(Exception):
    """VPS недоступен или ответил ошибкой."""


def _with_tunnel(body: dict, tunnel_url: str | None, tunnel_port: int | None) -> dict:
    """Добавляет адрес туннеля узла, только если он задан.

    Старые узлы и тесты шлют ровно то же тело, что раньше: лишних null-полей нет,
    и сервер не должен отличать «не заявлено» от «заявлено пустым».
    """
    if tunnel_url:
        body["tunnel_url"] = tunnel_url
    if tunnel_port:
        body["tunnel_port"] = int(tunnel_port)
    return body


class VpsClient:
    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        timeout: float = 20.0,
        transport=None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout
        self.transport = transport  # для тестов: httpx.MockTransport

    def _params(self, extra: dict | None = None) -> dict:
        params = {
            "u": self.user,
            "p": self.password,
            "v": API_VERSION,
            "c": CLIENT_NAME,
            "f": "json",
        }
        if extra:
            params.update(extra)
        return params

    def _request(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        params: dict | None = None,
        headers: dict | None = None,
    ) -> dict:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self.timeout, transport=self.transport) as client:
                response = client.request(
                    method,
                    url,
                    params=self._params(params),
                    json=body,
                    headers=headers or {},
                )
        except httpx.HTTPError as exc:
            raise VpsError(f"VPS недоступен: {exc}") from exc

        if response.status_code >= 400:
            raise VpsError(f"VPS ответил {response.status_code}: {response.text[:200]}")

        try:
            payload = response.json()
        except ValueError as exc:
            raise VpsError("VPS вернул не JSON") from exc

        if isinstance(payload, dict) and "subsonic-response" in payload:
            sr = payload["subsonic-response"]
            if sr.get("status") == "failed":
                raise VpsError(sr.get("error", {}).get("message", "ошибка VPS"))
            return sr
        if isinstance(payload, dict) and payload.get("status") == "failed":
            raise VpsError(payload.get("error", "ошибка VPS"))
        return payload

    # --- сеть ---

    def register_peer(
        self,
        name: str,
        endpoint: str | None = None,
        tunnel_url: str | None = None,
        tunnel_port: int | None = None,
    ) -> dict:
        body: dict = {"name": name, "endpoint": endpoint}
        return self._request("POST", "/api/network/register", _with_tunnel(body, tunnel_url, tunnel_port))

    def have(
        self,
        peer_id: str,
        secret: str,
        shares: list[dict],
        endpoint: str | None,
        full: bool = True,
        tunnel_url: str | None = None,
        tunnel_port: int | None = None,
    ) -> dict:
        body: dict = {"blobs": shares, "endpoint": endpoint, "full": full}
        return self._request(
            "POST",
            f"/api/network/{peer_id}/have",
            _with_tunnel(body, tunnel_url, tunnel_port),
            headers={"x-peer-secret": secret},
        )

    def lookup_peers(self, sha256: str) -> dict:
        return self._request("GET", f"/api/network/{sha256}/peers")

    def stats(self) -> dict:
        return self._request("GET", "/api/network/stats")

    def availability(self, track_id: str) -> dict:
        """Откуда брать трек: пиры / библиотека / интернет."""
        return self._request("GET", f"/api/track/{track_id}/availability")

    # --- сигналинг WebRTC ---
    # Сервер только пересылает offer/answer/ice. Медиа идёт напрямую пир→пир.

    def rtc_signal(
        self,
        peer_id: str,
        secret: str,
        *,
        session_id: str,
        to_peer: str,
        kind: str,
        payload: dict,
    ) -> dict:
        return self._request(
            "POST",
            "/api/rtc/signal",
            {
                "session_id": session_id,
                "from_peer": peer_id,
                "to_peer": to_peer,
                "kind": kind,
                "payload": payload,
            },
            headers={"x-peer-secret": secret},
        )

    def rtc_poll(self, peer_id: str, secret: str) -> list[dict]:
        payload = self._request(
            "GET",
            "/api/rtc/poll",
            params={"peer_id": peer_id},
            headers={"x-peer-secret": secret},
        )
        return payload.get("signals", [])

    # --- задания ---

    def next_job(self) -> dict | None:
        return self._request("GET", "/api/jobs/next").get("job")

    def finish_job(self, job_id: int, **fields) -> dict:
        return self._request("POST", f"/api/jobs/{job_id}", fields)
