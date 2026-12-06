"""Tiny JSON-file store: one file per gift at data/gifts/<id>.json."""
from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime, timezone

from .config import GIFTS_DIR

_lock = threading.Lock()


def _path(gift_id: str):
    if not gift_id.isalnum():
        raise KeyError(gift_id)
    return GIFTS_DIR / f"{gift_id}.json"


def create(sender_name: str, budget: float) -> dict:
    gift = {
        "id": secrets.token_hex(4),
        "admin_token": secrets.token_urlsafe(12),
        "sender_name": sender_name,
        "budget": budget,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "friend": None,
        "liked": [],
        "passed": [],
        "status": "waiting_for_friend",  # -> profiled -> swiped -> recommended
        "result": None,
    }
    save(gift)
    return gift


def load(gift_id: str) -> dict:
    p = _path(gift_id)
    if not p.exists():
        raise KeyError(gift_id)
    return json.loads(p.read_text(encoding="utf-8"))


def save(gift: dict) -> None:
    GIFTS_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        _path(gift["id"]).write_text(json.dumps(gift, indent=2), encoding="utf-8")


def update(gift_id: str, **fields) -> dict:
    gift = load(gift_id)
    gift.update(fields)
    save(gift)
    return gift
