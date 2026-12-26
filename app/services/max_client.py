from __future__ import annotations

import logging
import ssl
import time
from pathlib import Path
from typing import Any

import certifi
import httpx

from ..config import Settings

logger = logging.getLogger(__name__)


class MaxApiError(Exception):
    def __init__(self, status_code: int, code: str = "", message: str = ""):
        self.status_code = status_code
        self.code = code
        self.message = message or f"HTTP {status_code}"
        super().__init__(f"MAX API {status_code} {code}: {self.message}".strip())

    @property
    def is_forbidden(self) -> bool:
        return self.status_code in (401, 403)


class MaxClient:
    def __init__(
        self,
        token: str,
        base_url: str = "https://platform-api2.max.ru",
        ca_bundle_path: Path | None = None,
        timeout: float = 25.0,
    ) -> None:
        self.token = token.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.ssl_context = self._build_ssl_context(ca_bundle_path)
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": self.token},
            timeout=timeout,
            verify=self.ssl_context,
        )

    @staticmethod
    def _build_ssl_context(ca_bundle_path: Path | None) -> ssl.SSLContext:
        ctx = ssl.create_default_context(cafile=certifi.where())
        if ca_bundle_path is not None and Path(ca_bundle_path).exists():
            ctx.load_verify_locations(cafile=str(ca_bundle_path))
        return ctx

    def close(self) -> None:
        self._client.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        retries: int = 3,
    ) -> dict[str, Any]:
        if not self.token:
            raise MaxApiError(401, "no_token", "Токен бота MAX не настроен")
        last_error: Exception | None = None
        for attempt in range(retries):
            try:
                response = self._client.request(method, path, params=params, json=json)
            except httpx.HTTPError as exc:
                last_error = exc
                if attempt < retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise MaxApiError(0, "network", str(exc)) from exc
            if response.status_code == 429 or response.status_code >= 500:
                last_error = MaxApiError(response.status_code, "retryable", response.text[:300])
                if attempt < retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                code, message = self._parse_error(response)
                raise MaxApiError(response.status_code, code, message)
            if response.status_code >= 400:
                code, message = self._parse_error(response)
                raise MaxApiError(response.status_code, code, message)
            try:
                data = response.json()
            except ValueError as exc:
                raise MaxApiError(response.status_code, "bad_json", response.text[:300]) from exc
            if isinstance(data, dict) and data.get("success") is False:
                raise MaxApiError(response.status_code, str(data.get("code", "")), str(data.get("message", "")))
            return data
        raise MaxApiError(0, "network", str(last_error or "unknown error"))

    @staticmethod
    def _parse_error(response: httpx.Response) -> tuple[str, str]:
        try:
            data = response.json()
            if isinstance(data, dict):
                return str(data.get("code", "")), str(data.get("message", ""))
        except ValueError:
            pass
        return "", response.text[:300]

    # --- API methods ---------------------------------------------------------

    def get_me(self) -> dict[str, Any]:
        return self._request("GET", "/me")

    def set_commands(self, commands: list[dict[str, str]]) -> dict[str, Any]:
        return self._request("PATCH", "/me/commands", json={"commands": commands})

    def register_webhook(self, url: str, secret: str, update_types: list[str]) -> dict[str, Any]:
        return self._request(
            "POST",
            "/subscriptions",
            json={"url": url, "update_types": update_types, "secret": secret},
        )

    def send_message(
        self,
        user_id: int,
        text: str,
        buttons: list[list[dict[str, Any]]] | None = None,
        notify: bool = True,
        image_url: str | None = None,
    ) -> dict[str, Any]:
        text = (text or "").strip()
        if len(text) > 4000:
            text = text[:3990].rstrip() + "\n…"
        body: dict[str, Any] = {"text": text, "notify": notify}
        attachments: list[dict[str, Any]] = []
        if image_url:
            attachments.append({"type": "image", "payload": {"url": str(image_url)}})
        if buttons:
            attachments.append(
                {
                    "type": "inline_keyboard",
                    "payload": {"buttons": buttons},
                }
            )
        if attachments:
            body["attachments"] = attachments
        return self._request("POST", "/messages", params={"user_id": int(user_id)}, json=body)

    def answer_callback(self, callback_id: str, notification: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if notification:
            body["notification"] = notification
        return self._request("POST", "/answers", params={"callback_id": callback_id}, json=body, retries=2)

    def download_url(self, url: str, max_bytes: int = 20 * 1024 * 1024) -> tuple[bytes, str]:
        """Скачивает вложение. Сначала без Authorization, при 401/403 — с токеном."""
        last_error: Exception | None = None
        for use_auth in (False, True):
            headers = {"Authorization": self.token} if use_auth else {}
            try:
                with httpx.Client(
                    timeout=40.0,
                    follow_redirects=True,
                    verify=self.ssl_context,
                    headers=headers,
                ) as client:
                    with client.stream("GET", url) as response:
                        if response.status_code in (401, 403) and not use_auth:
                            last_error = MaxApiError(response.status_code, "download_forbidden", "нет доступа к файлу")
                            continue
                        if response.status_code >= 400:
                            raise MaxApiError(response.status_code, "download_failed", response.text[:200])
                        length = response.headers.get("content-length")
                        if length and int(length) > max_bytes:
                            raise MaxApiError(413, "file_too_large", "Файл больше допустимого размера")
                        chunks: list[bytes] = []
                        size = 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > max_bytes:
                                raise MaxApiError(413, "file_too_large", "Файл больше допустимого размера")
                            chunks.append(chunk)
                        content_type = response.headers.get("content-type", "application/octet-stream").split(";")[0].strip()
                        return b"".join(chunks), content_type or "application/octet-stream"
            except httpx.HTTPError as exc:
                last_error = exc
                break
        if isinstance(last_error, MaxApiError):
            raise last_error
        raise MaxApiError(0, "download_failed", str(last_error or "не удалось скачать файл"))


def build_max_client(settings: Settings) -> MaxClient | None:
    if not settings.max_bot_token.strip():
        return None
    return MaxClient(
        token=settings.max_bot_token,
        base_url=settings.max_api_base,
        ca_bundle_path=settings.ca_bundle_path,
    )


def cb_button(text: str, payload: str) -> dict[str, Any]:
    return {"type": "callback", "text": text, "payload": payload}


def link_button(text: str, url: str) -> dict[str, Any]:
    return {"type": "link", "text": text, "url": url}
