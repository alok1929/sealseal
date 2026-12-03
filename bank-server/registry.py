"""Session registry: one temporary 16-bit identity per call."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from db import get_db
from settings import BANK_AGENT, BANK_ID, BANK_NAME, REGISTRY_MAX_HAMMING, REGISTRY_TAU

NBITS = 16


def _hamming(a: list[int], b: list[int]) -> int:
    return sum(int(x) != int(y) for x, y in zip(a, b))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def random_bits(nbits: int = NBITS) -> list[int]:
    value = secrets.randbits(nbits)
    return [(value >> (nbits - 1 - i)) & 1 for i in range(nbits)]


async def ensure_bank() -> None:
    db = get_db()
    await db.banks.update_one(
        {"_id": BANK_ID},
        {
            "$set": {
                "bank_name": BANK_NAME,
                "agent": BANK_AGENT,
                "updated_at": _utcnow(),
            },
            "$setOnInsert": {"created_at": _utcnow()},
        },
        upsert=True,
    )
    logger.info("Registry bank ready id={} name={}", BANK_ID, BANK_NAME)


async def open_session(*, call_id: str | None = None) -> dict[str, Any]:
    cid = (call_id or "").strip() or str(uuid.uuid4())
    bits = random_bits()
    now = _utcnow()
    doc = {
        "_id": cid,
        "call_id": cid,
        "bank_id": BANK_ID,
        "bank_name": BANK_NAME,
        "bits": bits,
        "status": "live",
        "created_at": now,
        "updated_at": now,
        "resolves": [],
    }
    db = get_db()
    await db.sessions.replace_one({"_id": cid}, doc, upsert=True)
    logger.info("Session opened call_id={} bits={}", cid, "".join(str(b) for b in bits))
    return {
        "call_id": cid,
        "bank_id": BANK_ID,
        "bank_name": BANK_NAME,
        "status": "live",
    }


async def get_session_bits(call_id: str) -> list[int] | None:
    db = get_db()
    doc = await db.sessions.find_one({"_id": call_id, "status": "live"})
    if not doc:
        return None
    bits = doc.get("bits")
    if not isinstance(bits, list) or len(bits) != NBITS:
        return None
    return [int(b) for b in bits]


async def resolve_session(
    call_id: str,
    *,
    bits: list[int],
    score: float,
    window_ms: float,
    path: str,
) -> dict[str, Any]:
    db = get_db()
    doc = await db.sessions.find_one({"_id": call_id})
    now = _utcnow()
    record = {
        "bits": bits,
        "score": score,
        "window_ms": window_ms,
        "path": path,
        "at": now,
    }

    if not doc or doc.get("status") != "live":
        record["result"] = "no_session"
        if doc:
            await db.sessions.update_one(
                {"_id": call_id},
                {"$push": {"resolves": record}, "$set": {"updated_at": now}},
            )
        return {"verified": False, "reason": "no_session"}

    expected = [int(b) for b in doc.get("bits") or []]
    got = [int(b) for b in bits]
    distance = _hamming(expected, got) if len(expected) == len(got) else NBITS
    record["hamming"] = distance
    match = distance <= REGISTRY_MAX_HAMMING and score >= REGISTRY_TAU
    if match:
        record["result"] = "verified"
        await db.sessions.update_one(
            {"_id": call_id},
            {"$push": {"resolves": record}, "$set": {"updated_at": now}},
        )
        return {
            "verified": True,
            "bank_name": doc.get("bank_name") or BANK_NAME,
            "bank_id": doc.get("bank_id") or BANK_ID,
            "hamming": distance,
        }

    record["result"] = "mismatch" if distance > REGISTRY_MAX_HAMMING else "low_score"
    await db.sessions.update_one(
        {"_id": call_id},
        {"$push": {"resolves": record}, "$set": {"updated_at": now}},
    )
    return {"verified": False, "reason": record["result"], "hamming": distance}


async def close_session(call_id: str) -> dict[str, Any]:
    db = get_db()
    now = _utcnow()
    result = await db.sessions.update_one(
        {"_id": call_id},
        {"$set": {"status": "closed", "closed_at": now, "updated_at": now}},
    )
    logger.info("Session closed call_id={} matched={}", call_id, result.matched_count)
    return {"call_id": call_id, "status": "closed"}


async def file_exception(
    call_id: str,
    *,
    score: float,
    bits: list[int] | None,
    calling: str | None,
    called: str | None,
) -> dict[str, Any]:
    db = get_db()
    now = _utcnow()
    report = {
        "call_id": call_id,
        "score": score,
        "bits": bits,
        "calling": calling,
        "called": called,
        "at": now,
    }
    await db.exceptions.insert_one(report)
    logger.info("Exception report call_id={} score={}", call_id, score)
    return {"ok": True}
