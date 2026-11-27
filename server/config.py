"""Load API keys and lab settings from .env (lab dir, then repo root)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
_REPO = _ROOT.parent

load_dotenv(_ROOT / ".env")
load_dotenv(_REPO / ".env")
load_dotenv(_REPO / "VoicEra" / ".env")

SAMPLE_RATE = int(os.environ.get("LAB_SAMPLE_RATE", "16000"))
GREETING = os.environ.get(
    "LAB_GREETING",
    "Hi, I'm the AudioSeal lab assistant. Watermarking is off until you turn it on in the dashboard.",
)
SYSTEM_PROMPT = os.environ.get(
    "LAB_SYSTEM_PROMPT",
    "You are a friendly voice assistant in a short demo call. "
    "Keep replies brief (one or two sentences).",
)

OPENAI_API_KEY = (os.environ.get("OPENAI_API_KEY") or "").strip()
CARTESIA_API_KEY = (os.environ.get("CARTESIA_API_KEY") or "").strip()
DEEPGRAM_API_KEY = (os.environ.get("DEEPGRAM_API_KEY") or "").strip()


def require_keys() -> None:
    missing = []
    if not DEEPGRAM_API_KEY:
        missing.append("DEEPGRAM_API_KEY")
    if not CARTESIA_API_KEY:
        missing.append("CARTESIA_API_KEY")
    if not OPENAI_API_KEY:
        missing.append("OPENAI_API_KEY")
    if missing:
        raise RuntimeError(
            "Missing env vars (set in audioseal-lab/.env or audio-shit/.env): "
            + ", ".join(missing)
        )