from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .config import ConfigManager
from .store import BridgeStore

logger = logging.getLogger("agy_remote.push")


class PushDispatcher:
    """Sends iOS Web Push (VAPID) alerts when permissions or questions arrive."""

    def __init__(self, cfg_mgr: ConfigManager, store: BridgeStore) -> None:
        self.cfg_mgr = cfg_mgr
        self.store = store

    def _send_one_sync(self, sub: dict[str, Any], payload: dict[str, Any]) -> str | None:
        try:
            from py_vapid import Vapid
            from pywebpush import webpush, WebPushException
        except ImportError:
            return "pywebpush_missing"

        cfg = self.cfg_mgr.config
        if not cfg.vapid_private_key:
            return "vapid_not_configured"

        try:
            vapid_obj = Vapid.from_pem(cfg.vapid_private_key.encode("utf-8"))
            sub_claim = cfg.vapid_subject
            if not sub_claim or sub_claim.endswith("@localhost"):
                sub_claim = "mailto:agyremote@example.com"
            webpush(
                subscription_info={"endpoint": sub["endpoint"], "keys": sub["keys"]},
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=vapid_obj,
                vapid_claims={"sub": sub_claim},
                ttl=180,
            )
            return None
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (404, 410):
                self.store.delete_push_subscription(sub["endpoint"])
                return "expired_removed"
            logger.warning("WebPush failed (%s): %s", status, exc)
            return str(exc)
        except Exception as exc:
            logger.warning("WebPush error: %s", exc)
            return str(exc)

    async def notify(self, *, title: str, body: str, tag: str = "agy-remote", url: str = "/", data: dict[str, Any] | None = None) -> dict[str, Any]:
        subs = self.store.list_push_subscriptions()
        if not subs:
            return {"sent": 0, "errors": []}
        payload = {
            "title": title,
            "body": body[:240],
            "tag": tag,
            "url": url,
            "data": data or {},
        }
        sent = 0
        errors: list[str] = []
        for sub in subs:
            err = await asyncio.to_thread(self._send_one_sync, sub, payload)
            if err is None:
                sent += 1
            else:
                errors.append(err)
        return {"sent": sent, "errors": errors}
