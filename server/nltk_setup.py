"""Point NLTK at the bundled punkt_tab (Pipecat TTS sentence splitting)."""

from __future__ import annotations

import os
from pathlib import Path

_SERVER = Path(__file__).resolve().parent
_CANDIDATES = (
    _SERVER / "nltk_data",
    _SERVER.parent.parent / "VoicEra" / "apps" / "runtime" / "nltk_data",
)


def configure_nltk() -> Path | None:
    """Set NLTK_DATA before pipecat/nltk load tokenizers."""
    if os.environ.get("NLTK_DATA"):
        root = Path(os.environ["NLTK_DATA"])
        if (root / "tokenizers/punkt_tab/english").is_dir():
            return root

    for root in _CANDIDATES:
        eng = root / "tokenizers/punkt_tab/english"
        if not eng.is_dir():
            continue
        os.environ["NLTK_DATA"] = str(root)
        return root

    return None


def verify_punkt_tab() -> None:
    import nltk

    nltk.data.find("tokenizers/punkt_tab/english/")


def init_nltk() -> None:
    root = configure_nltk()
    if root is None:
        raise RuntimeError(
            "punkt_tab bundle not found. Symlink VoicEra bundle: "
            "ln -sf ../../VoicEra/apps/runtime/nltk_data server/nltk_data"
        )
    # NLTK refuses group/world-writable data dirs (security).
    try:
        root.chmod(0o755)
        for path in root.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
            else:
                path.chmod(0o644)
    except OSError:
        pass
    verify_punkt_tab()