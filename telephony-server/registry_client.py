"""HTTP client for the bank-server registry."""

from __future__ import annotations

from typing import Any

import httpx
from loguru import logger

from settings import REGISTRY_BASE_URL


async def resolve(
    call_id: str,
    *,
    bits: list[int],
    score: float,
    window_ms: float,
    path: str,
) -> dict[str, Any]:
    url = f"{REGISTRY_BASE_URL}/sessions/{call_id}/resolve"
    body = {
        "bits": bits,
        "score": score,
        "window_ms": window_ms,
        "path": path,
    }
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()
        logger.info(
            "Resolve call_id={} verified={} score={:.3f}",
            call_id,
            data.get("verified"),
            score,
        )
        return data


async def file_exception(
    call_id: str,
    *,
    score: float,
    bits: list[int] | None,
) -> None:
    url = f"{REGISTRY_BASE_URL}/sessions/{call_id}/exception"
    body = {"score": score, "bits": bits}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=body)
            resp.raise_for_status()
    except Exception as exc:
        logger.warning("Exception report failed call_id={}: {}", call_id, exc)
