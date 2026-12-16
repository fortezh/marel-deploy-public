from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger("marel_deploy.ha_notify")


class HANotifier:
    def __init__(self, ha_url: str, notify_service: str, ha_token: str, timeout: float = 5.0) -> None:
        self.ha_url = ha_url.rstrip("/")
        self.notify_service = notify_service.lstrip("/")
        self.ha_token = ha_token.strip()
        self.timeout = timeout

    def notify(self, title: str, message: str, data: dict[str, Any] | None = None) -> bool:
        if not self.ha_token:
            logger.info("HA_TOKEN not configured — skipping Home Assistant notification (%s).", title)
            return False
        url = f"{self.ha_url}/api/services/{self.notify_service}"
        payload: dict[str, Any] = {"title": title, "message": message}
        if data:
            payload["data"] = data
        headers = {
            "Authorization": f"Bearer {self.ha_token}",
            "Content-Type": "application/json",
        }
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(url, json=payload, headers=headers)
                resp.raise_for_status()
            logger.info("Home Assistant notification sent: %s", title)
            return True
        except Exception as exc:
            logger.warning("Home Assistant notification failed (%s): %s", title, exc)
            return False
