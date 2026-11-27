"""File-backed AudioSeal diagnostics (async queue writer, no audio path changes)."""

from __future__ import annotations

import io
import json
import os
import queue
import threading
import time
import wave
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np

_LOG_ROOT = Path(__file__).resolve().parents[1] / "logs" / "audioseal"
_writer: LogWriter | None = None
_call_starts: dict[str, float] = {}
_call_lock = threading.Lock()


def log_root() -> Path:
    return _LOG_ROOT


@dataclass
class CallDiagnostics:
    call_id: str
    mono_start: float = field(default_factory=time.monotonic)
    last_session_end_wall: float | None = None
    utterance_seq: int = 0

    def t_ms(self) -> float:
        return (time.monotonic() - self.mono_start) * 1000.0


_calls: dict[str, CallDiagnostics] = {}


def register_call(call_id: str) -> CallDiagnostics:
    with _call_lock:
        ctx = CallDiagnostics(call_id=call_id)
        _calls[call_id] = ctx
        _call_starts[call_id] = ctx.mono_start
        return ctx


def get_call(call_id: str | None) -> CallDiagnostics | None:
    if not call_id:
        return None
    with _call_lock:
        return _calls.get(call_id)


def call_t_ms(call_id: str | None) -> float:
    ctx = get_call(call_id)
    if ctx is None:
        return 0.0
    return ctx.t_ms()


class LogWriter:
    def __init__(self) -> None:
        _LOG_ROOT.mkdir(parents=True, exist_ok=True)
        self._q: queue.Queue[tuple[str, Any] | None] = queue.Queue(maxsize=10_000)
        self._thread = threading.Thread(target=self._run, name="audioseal-log-writer", daemon=True)
        self._started = False

    def start(self) -> None:
        if not self._started:
            self._thread.start()
            self._started = True

    def stop(self) -> None:
        self._q.put(None)
        self._thread.join(timeout=5.0)

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            kind, payload = item
            try:
                if kind == "line":
                    path, line = payload
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as f:
                        f.write(line)
                        if not line.endswith("\n"):
                            f.write("\n")
                elif kind == "json":
                    path, obj = payload
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(obj, separators=(",", ":")))
                        f.write("\n")
                elif kind == "settings":
                    path, obj = payload
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(obj, indent=2), encoding="utf-8")
                elif kind == "wav":
                    path, samples, rate = payload
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _write_wav(path, samples, rate)
            except Exception:
                pass
            finally:
                self._q.task_done()

    def enqueue_line(self, path: Path, line: str) -> None:
        try:
            self._q.put_nowait(("line", (path, line)))
        except queue.Full:
            pass

    def enqueue_json(self, path: Path, obj: dict[str, Any]) -> None:
        try:
            self._q.put_nowait(("json", (path, obj)))
        except queue.Full:
            pass

    def enqueue_settings(self, path: Path, obj: dict[str, Any]) -> None:
        try:
            self._q.put_nowait(("settings", (path, obj)))
        except queue.Full:
            pass

    def enqueue_wav(self, path: Path, samples: np.ndarray, sample_rate: int) -> None:
        try:
            self._q.put_nowait(("wav", (path, samples.copy(), sample_rate)))
        except queue.Full:
            pass


def init_writer() -> LogWriter:
    global _writer
    if _writer is None:
        _writer = LogWriter()
        _writer.start()
    return _writer


def writer() -> LogWriter:
    return init_writer()


def _blocks_path(call_id: str) -> Path:
    return _LOG_ROOT / f"{call_id}.blocks.jsonl"


def _sessions_path(call_id: str) -> Path:
    return _LOG_ROOT / f"{call_id}.sessions.jsonl"


def _notes_path(call_id: str) -> Path:
    return _LOG_ROOT / f"{call_id}.notes.jsonl"


def log_block(
    call_id: str,
    *,
    session_id: int,
    block_idx: int,
    seal_on: bool,
    speech_rms: float,
    speech_peak: float,
    residual_rms: float,
    residual_peak: float,
    out_peak: float,
    compute_ms: float,
    queue_ms: float,
    pending_samples: int,
) -> None:
    row = {
        "call_id": call_id,
        "session_id": session_id,
        "block_idx": block_idx,
        "t_ms": round(call_t_ms(call_id), 3),
        "seal_on": seal_on,
        "speech_rms": speech_rms,
        "speech_peak": speech_peak,
        "residual_rms": residual_rms,
        "residual_peak": residual_peak,
        "out_peak": out_peak,
        "compute_ms": round(compute_ms, 3),
        "queue_ms": round(queue_ms, 3),
        "pending_samples": pending_samples,
    }
    writer().enqueue_json(_blocks_path(call_id), row)


def log_session(
    call_id: str,
    *,
    session_id: int,
    seal_on: bool,
    begin_wall_ms: float | None,
    begin_duration_ms: float | None,
    end_reason: str,
    tts_provider: str,
    idle_gap_s: float | None,
    first_chunk_samples: int | None,
    first_chunk_arrival_ms: float | None,
    n_blocks: int,
) -> None:
    ctx = get_call(call_id)
    if ctx and end_reason in ("bot_stopped", "cancel", "end", "toggle"):
        ctx.last_session_end_wall = time.time()
    row = {
        "session_id": session_id,
        "call_id": call_id,
        "seal_on": seal_on,
        "begin_ms": begin_wall_ms,
        "begin_duration_ms": begin_duration_ms,
        "end_reason": end_reason,
        "tts_provider": tts_provider,
        "idle_gap_s": idle_gap_s,
        "first_chunk_samples": first_chunk_samples,
        "first_chunk_arrival_ms": first_chunk_arrival_ms,
        "n_blocks": n_blocks,
        "t_ms_end": round(call_t_ms(call_id), 3),
    }
    writer().enqueue_json(_sessions_path(call_id), row)


def log_note(call_id: str, *, text: str) -> float:
    t_ms = call_t_ms(call_id)
    row = {"t_ms": round(t_ms, 3), "call_id": call_id, "text": text}
    writer().enqueue_json(_notes_path(call_id), row)
    return t_ms


def write_settings_snapshot(obj: dict[str, Any]) -> None:
    writer().enqueue_settings(_LOG_ROOT / "settings.json", obj)


def dump_session_wavs(
    call_id: str,
    session_id: int,
    tts_samples: np.ndarray,
    out_samples: np.ndarray,
    sample_rate: int,
) -> None:
    base = _LOG_ROOT / call_id
    w = writer()
    w.enqueue_wav(base / f"s{session_id}_tts.wav", tts_samples, sample_rate)
    w.enqueue_wav(base / f"s{session_id}_out.wav", out_samples, sample_rate)


def build_call_logs_zip(call_id: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if _LOG_ROOT.is_dir():
            for path in _LOG_ROOT.rglob("*"):
                if not path.is_file():
                    continue
                if call_id not in path.name and path.parent.name != call_id:
                    continue
                arc = path.relative_to(_LOG_ROOT.parent).as_posix()
                zf.write(path, arcname=arc)
        settings = _LOG_ROOT / "settings.json"
        if settings.is_file():
            zf.write(settings, arcname="audioseal/settings.json")
    return buf.getvalue()


def _write_wav(path: Path, samples: np.ndarray, sample_rate: int) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = (clipped * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def block_metrics(block: np.ndarray) -> tuple[float, float]:
    if block.size == 0:
        return 0.0, 0.0
    peak = float(np.max(np.abs(block)))
    rms = float(np.sqrt(np.mean(np.square(block.astype(np.float64)))))
    return rms, peak


def idle_gap_before_session(call_id: str) -> float | None:
    ctx = get_call(call_id)
    if ctx is None or ctx.last_session_end_wall is None:
        return None
    return time.time() - ctx.last_session_end_wall


def next_utterance_session(call_id: str) -> int:
    ctx = get_call(call_id)
    if ctx is None:
        return 0
    ctx.utterance_seq += 1
    return ctx.utterance_seq