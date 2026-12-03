"""MongoDB connection for the Kavach registry."""

from __future__ import annotations

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from settings import MONGO_DB, MONGO_URI

_client: AsyncIOMotorClient | None = None


def get_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(MONGO_URI)
    return _client


def get_db() -> AsyncIOMotorDatabase:
    return get_client()[MONGO_DB]


async def close_client() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None
