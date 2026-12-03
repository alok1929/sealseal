#!/usr/bin/env python3
"""E2E: verbose live progress + DB trail + staged summary + timings."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import websockets
from dotenv import load_dotenv
from loguru import logger

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

sys.path.insert(0, str(ROOT / ".venv/lib/python3.11/site-packages"))

from pipecat.frames.frames import (  # noqa: E402
    InputAudioRawFrame,
    InputTransportMessageFrame,
    OutputAudioRawFrame,
    TextFrame,
    TranscriptionFrame,
)
from pipecat.serializers.protobuf import ProtobufFrameSerializer  # noqa: E402

BANK_HTTP = os.environ.get("BANK_HTTP", "http://127.0.0.1:8781")
AGENT_WS = os.environ.get("AGENT_WS", "ws://127.0.0.1:8780")
TELEPHONY_WS = os.environ.get("TELEPHONY_WS", "ws://127.0.0.1:8782")
MONGO_URI = os.environ.get("MONGO_URI", "mongodb://127.0.0.1:27017")
MONGO_DB = os.environ.get("MONGO_DB", "kavach")
DEEPGRAM_API_KEY = (os.environ.get("DEEPGRAM_API_KEY") or "").strip()
SAMPLE_RATE = 16000
USER_TEXT = "hey how are you"


def fmt_bits(bits: list[int] | None) -> str:
    if not bits:
        return "(unknown)"
    return "".join(str(int(b)) for b in bits)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value


def print_db(action: str, detail: str = "") -> None:
    suffix = f" — {detail}" if detail else ""
    print(f"   [db] {action}{suffix}")


async def synth_user_pcm(text: str) -> bytes:
    if not DEEPGRAM_API_KEY:
        raise RuntimeError("DEEPGRAM_API_KEY missing")
    url = (
        "https://api.deepgram.com/v1/speak"
        "?model=aura-asteria-en&encoding=linear16&sample_rate=16000"
    )
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            url,
            headers={
                "Authorization": f"Token {DEEPGRAM_API_KEY}",
                "Content-Type": "application/json",
            },
            json={"text": text},
        )
        resp.raise_for_status()
        return resp.content


async def mongo_get_session(call_id: str) -> dict[str, Any] | None:
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(MONGO_URI)
    try:
        doc = await client[MONGO_DB].sessions.find_one({"_id": call_id})
        return dict(doc) if doc else None
    finally:
        client.close()


async def mongo_get_bank(bank_id: str) -> dict[str, Any] | None:
    from motor.motor_asyncio import AsyncIOMotorClient

    client = AsyncIOMotorClient(MONGO_URI)
    try:
        doc = await client[MONGO_DB].banks.find_one({"_id": bank_id})
        return dict(doc) if doc else None
    finally:
        client.close()


def dump_session(doc: dict[str, Any] | None, *, label: str) -> None:
    print_db(f"read {MONGO_DB}.sessions", label)
    if not doc:
        print("      (no document)")
        return
    slim = {
        "_id": doc.get("_id"),
        "bank_id": doc.get("bank_id"),
        "bank_name": doc.get("bank_name"),
        "bits": fmt_bits(doc.get("bits") if isinstance(doc.get("bits"), list) else None),
        "status": doc.get("status"),
        "resolves_count": len(doc.get("resolves") or []),
        "created_at": _jsonable(doc.get("created_at")),
        "updated_at": _jsonable(doc.get("updated_at")),
        "closed_at": _jsonable(doc.get("closed_at")),
    }
    print(f"      {json.dumps(slim, indent=2).replace(chr(10), chr(10) + '      ')}")
    resolves = doc.get("resolves") or []
    if resolves:
        print(f"      resolves ({len(resolves)}):")
        for i, row in enumerate(resolves):
            print(
                f"        [{i}] result={row.get('result')} "
                f"score={row.get('score')} hamming={row.get('hamming')} "
                f"path={row.get('path')} bits={fmt_bits(row.get('bits'))}"
            )


async def main() -> int:
    logger.remove()
    logger.add(sys.stderr, level="DEBUG")

    t_all = time.monotonic()
    timings: dict[str, float] = {}
    db_events: list[str] = []

    print("1) health checks + AudioSeal models")
    async with httpx.AsyncClient(timeout=5.0) as client:
        agent = (await client.get("http://127.0.0.1:8780/health")).json()
        print(f"   agent: {agent}")

        bank = (await client.get(f"{BANK_HTTP}/health")).json()
        enc = bank.get("audioseal_encoder") or {}
        print(f"   bank: status={bank.get('status')}")
        print(
            f"   bank AudioSeal ENCODER loaded={enc.get('loaded')} "
            f"model={enc.get('model')} device={enc.get('device')} "
            f"frame_size={enc.get('frame_size')}"
        )
        if not enc.get("loaded"):
            print("   ERROR: bank-server does not have the AudioSeal encoder loaded")

        tel = (await client.get("http://127.0.0.1:8782/health")).json()
        det = tel.get("audioseal_detector") or {}
        print(f"   telephony: status={tel.get('status')} path_default={tel.get('path_default')}")
        print(
            f"   telephony AudioSeal DETECTOR (decoder) loaded={det.get('loaded')} "
            f"model={det.get('model')} device={det.get('device')}"
        )
        if not det.get("loaded"):
            print("   ERROR: telephony-server does not have the AudioSeal detector loaded")
    print_db(f"mongo {MONGO_URI} / db={MONGO_DB}")

    print("2) open registry session")
    print_db("WRITE", f"{MONGO_DB}.sessions ← new live call + temporary 16-bit identity")
    t0 = time.monotonic()
    async with httpx.AsyncClient(timeout=5.0) as client:
        session = (await client.post(f"{BANK_HTTP}/sessions", json={})).json()
    call_id = session["call_id"]
    bank_name = session.get("bank_name", "bank")
    bank_id = session.get("bank_id", "hdfc-card-alert")
    timings["open_session"] = time.monotonic() - t0
    db_events.append(f"INSERT/UPSERT sessions._id={call_id} status=live")

    print_db("READ", f"{MONGO_DB}.sessions.find(_id={call_id})")
    session_doc = await mongo_get_session(call_id)
    embedded = (
        [int(b) for b in session_doc["bits"]]
        if session_doc and isinstance(session_doc.get("bits"), list)
        else None
    )
    dump_session(session_doc, label="after open")

    print_db("READ", f"{MONGO_DB}.banks.find(_id={bank_id})")
    bank_doc = await mongo_get_bank(bank_id)
    if bank_doc:
        print(
            f"      bank={json.dumps({k: _jsonable(v) for k, v in bank_doc.items() if k != '_id'}, default=str)}"
        )
    print(f"   call_id={call_id} bank={bank_name}")
    print(f"   embedded value (session)={fmt_bits(embedded)}")

    print(f"3) synthesize user line: {USER_TEXT!r}")
    t0 = time.monotonic()
    user_pcm = await synth_user_pcm(USER_TEXT)
    timings["synth_user"] = time.monotonic() - t0
    print(f"   pcm bytes={len(user_pcm)} (~{len(user_pcm) / (SAMPLE_RATE * 2):.2f}s)")

    serializer = ProtobufFrameSerializer()
    greeting_audio = 0
    reply_audio = 0
    greeting_bot_lines: list[str] = []
    reply_bot_lines: list[str] = []
    texts: list[str] = []
    transcripts: list[str] = []
    verdicts: list[dict] = []
    t_first_bot_audio: float | None = None
    t_first_reply_audio: float | None = None
    t_first_verdict: float | None = None
    t_reply_verdict: float | None = None
    last_logged_resolves = 0

    events_url = f"{TELEPHONY_WS}/v1/calls/{call_id}/events"
    agent_url = f"{AGENT_WS}/ws?call_id={call_id}"
    sent_user = asyncio.Event()
    t_connect = time.monotonic()

    print("4) connect events + agent websocket")
    async with websockets.connect(events_url, max_size=8 * 1024 * 1024) as events_ws, websockets.connect(
        agent_url, max_size=8 * 1024 * 1024
    ) as agent_ws:

        async def refresh_resolves_from_db(reason: str) -> None:
            nonlocal last_logged_resolves
            doc = await mongo_get_session(call_id)
            if not doc:
                return
            resolves = doc.get("resolves") or []
            if len(resolves) <= last_logged_resolves:
                return
            new_rows = resolves[last_logged_resolves:]
            last_logged_resolves = len(resolves)
            print_db(
                "WRITE",
                f"{MONGO_DB}.sessions.resolves $push x{len(new_rows)} ({reason})",
            )
            for row in new_rows:
                print(
                    f"      + resolve result={row.get('result')} "
                    f"score={row.get('score')} hamming={row.get('hamming')} "
                    f"bits={fmt_bits(row.get('bits'))}"
                )
                db_events.append(
                    f"PUSH sessions.resolves result={row.get('result')} score={row.get('score')}"
                )

        async def pump_events() -> None:
            nonlocal t_first_verdict, t_reply_verdict
            try:
                async for raw in events_ws:
                    if not isinstance(raw, str) or '"verdict"' not in raw:
                        continue
                    msg = json.loads(raw)
                    if msg.get("type") != "verdict":
                        continue
                    verdicts.append(msg)
                    now = time.monotonic()
                    if t_first_verdict is None:
                        t_first_verdict = now
                    if sent_user.is_set() and t_reply_verdict is None:
                        t_reply_verdict = now
                    decoded_bits = fmt_bits(msg.get("bits"))
                    expected_bits = fmt_bits(embedded)
                    print(
                        f"   [telephony] detect window={msg.get('window_idx')} "
                        f"path={msg.get('path')} score={msg.get('score')} "
                        f"detect_ms={msg.get('detect_ms')}"
                    )
                    print(
                        f"   [telephony] decoded embedded value = {decoded_bits}"
                    )
                    print(
                        f"   [telephony] expected session value  = {expected_bits} "
                        f"→ verified={msg.get('verified')}"
                    )
                    print_db(
                        "telephony → bank POST /sessions/{id}/resolve",
                        f"decoded={decoded_bits}; registry compares + writes resolve row",
                    )
                    await refresh_resolves_from_db(
                        f"window={msg.get('window_idx')} verified={msg.get('verified')}"
                    )
            except websockets.ConnectionClosed:
                pass

        async def pump_agent() -> None:
            nonlocal greeting_audio, reply_audio, t_first_bot_audio, t_first_reply_audio
            try:
                async for raw in agent_ws:
                    if not isinstance(raw, (bytes, bytearray)):
                        continue
                    frame = await serializer.deserialize(bytes(raw))
                    if frame is None:
                        continue
                    if isinstance(frame, (OutputAudioRawFrame, InputAudioRawFrame)):
                        n = len(getattr(frame, "audio", None) or b"")
                        if n <= 0:
                            continue
                        now = time.monotonic()
                        if not sent_user.is_set():
                            if t_first_bot_audio is None:
                                t_first_bot_audio = now
                                print(f"   <- first audio chunk {n} bytes")
                            greeting_audio += n
                        else:
                            if t_first_reply_audio is None:
                                t_first_reply_audio = now
                                print(f"   <- first reply audio chunk {n} bytes")
                            reply_audio += n
                    elif isinstance(frame, TextFrame):
                        texts.append(frame.text)
                        print(f"   <- text: {frame.text!r}")
                    elif isinstance(frame, TranscriptionFrame):
                        transcripts.append(frame.text)
                        print(f"   <- transcript: {frame.text!r}")
                    elif isinstance(frame, InputTransportMessageFrame):
                        msg = frame.message if isinstance(frame.message, dict) else {}
                        kind = msg.get("type")
                        data = msg.get("data") or {}
                        text = data.get("text")
                        if kind == "user-transcription" and text:
                            transcripts.append(str(text))
                            print(f"   <- user-transcription: {text!r}")
                        elif kind == "bot-transcription" and text:
                            texts.append(str(text))
                            line = str(text).strip()
                            if sent_user.is_set():
                                reply_bot_lines.append(line)
                            else:
                                greeting_bot_lines.append(line)
                            print(f"   <- bot-transcription: {text!r}")
            except websockets.ConnectionClosed:
                pass

        events_task = asyncio.create_task(pump_events())
        agent_task = asyncio.create_task(pump_agent())

        print("5) wait for greeting audio")
        while greeting_audio < SAMPLE_RATE and time.monotonic() - t_connect < 20:
            await asyncio.sleep(0.2)
        print(
            f"   greeting_audio={greeting_audio} bytes after {time.monotonic() - t_connect:.1f}s"
        )
        while t_first_verdict is None and time.monotonic() - t_connect < 25:
            await asyncio.sleep(0.1)
        timings["greeting"] = time.monotonic() - t_connect
        dump_session(await mongo_get_session(call_id), label="after greeting watermark/resolves")

        silence = b"\x00" * (SAMPLE_RATE * 2)
        payload = user_pcm + silence
        frame_bytes = 640
        print("6) send simulated user audio")
        t_user = time.monotonic()
        for i in range(0, len(payload), frame_bytes):
            chunk = payload[i : i + frame_bytes]
            out = OutputAudioRawFrame(
                audio=chunk, sample_rate=SAMPLE_RATE, num_channels=1
            )
            blob = await serializer.serialize(out)
            if blob:
                await agent_ws.send(blob)
            await asyncio.sleep(0.02)
        sent_user.set()
        timings["send_user"] = time.monotonic() - t_user
        print("   user audio sent; waiting for bot reply…")

        t_reply = time.monotonic()
        while reply_audio < SAMPLE_RATE // 2 and time.monotonic() - t_reply < 45:
            await asyncio.sleep(0.25)
        print(f"   reply_audio={reply_audio} bytes after {time.monotonic() - t_reply:.1f}s")
        await asyncio.sleep(2.5)
        timings["reply"] = time.monotonic() - t_reply
        dump_session(await mongo_get_session(call_id), label="after reply watermark/resolves")

        agent_task.cancel()
        events_task.cancel()
        for task in (agent_task, events_task):
            try:
                await task
            except asyncio.CancelledError:
                pass

    print("7) close session")
    print_db("WRITE", f"{MONGO_DB}.sessions status=closed for {call_id}")
    async with httpx.AsyncClient(timeout=5.0) as client:
        await client.post(f"{BANK_HTTP}/sessions/{call_id}/close")
    db_events.append(f"UPDATE sessions._id={call_id} status=closed")
    final_doc = await mongo_get_session(call_id)
    dump_session(final_doc, label="after close")

    print("\n=== RESULT ===")
    print(f"greeting_audio_bytes={greeting_audio}")
    print(f"reply_audio_bytes={reply_audio}")
    print(f"texts={texts}")
    print(f"transcripts={transcripts}")
    print(f"verdicts={len(verdicts)} verified_any={any(v.get('verified') for v in verdicts)}")

    ai_text = " ".join(reply_bot_lines).strip()
    if not ai_text:
        ai_text = " ".join(greeting_bot_lines).strip() or "(no bot text received)"
    decoded = None
    for v in reversed(verdicts):
        if v.get("bits"):
            decoded = v["bits"]
            break

    def since(mark: float | None) -> str:
        if mark is None:
            return "n/a"
        return f"{(mark - t_all) * 1000:.0f} ms"

    print("\n=== FLOW ===")
    print(f"input - {USER_TEXT}")
    if transcripts:
        print(f"         (stt heard: {transcripts[-1].strip()})")
    print(f"ai generated - {ai_text}")
    print("sending it to bank server for adding the watermark")
    print(f"         (audio → bank at {since(t_first_reply_audio or t_first_bot_audio)})")
    print(f"watermark added with embedded value = {fmt_bits(embedded)}")
    print("sending data to telephony server")
    print(f"         (telephony detect at {since(t_reply_verdict or t_first_verdict)})")
    print("telephony server runs AudioSeal detector on ~1s audio window")
    if decoded is not None:
        print(f"telephony server decoded embedded value = {fmt_bits(decoded)}")
    else:
        print("telephony server decoded embedded value = (none)")
    print(f"registry expected embedded value          = {fmt_bits(embedded)}")
    print("telephony resolves against registry → database")
    print("writing session close to database")

    print("\n=== TELEPHONY DECODE ===")
    print("(this is where the embedded value is read back — telephony-server detector)")
    if not verdicts:
        print("  (no detect windows)")
    for v in verdicts:
        print(
            f"  window={v.get('window_idx')} "
            f"decoded={fmt_bits(v.get('bits'))} "
            f"score={v.get('score')} "
            f"verified={v.get('verified')} "
            f"path={v.get('path')} "
            f"detect_ms={v.get('detect_ms')}"
        )
    print(f"  session embedded value (from DB): {fmt_bits(embedded)}")
    if decoded is not None:
        print(f"  last decoded value (telephony):  {fmt_bits(decoded)}")


    print("\n=== DATABASE ===")
    print(f"mongo: {MONGO_URI}")
    print(f"db:    {MONGO_DB}")
    print("collections touched: banks, sessions")
    print("events:")
    for ev in db_events:
        print(f"  - {ev}")
    if final_doc:
        print("final session document:")
        print(
            json.dumps(
                {
                    "_id": final_doc.get("_id"),
                    "bank_id": final_doc.get("bank_id"),
                    "bank_name": final_doc.get("bank_name"),
                    "bits": fmt_bits(
                        final_doc.get("bits")
                        if isinstance(final_doc.get("bits"), list)
                        else None
                    ),
                    "status": final_doc.get("status"),
                    "resolves": [
                        {
                            "result": r.get("result"),
                            "score": r.get("score"),
                            "hamming": r.get("hamming"),
                            "path": r.get("path"),
                            "bits": fmt_bits(r.get("bits")),
                        }
                        for r in (final_doc.get("resolves") or [])
                    ],
                    "created_at": _jsonable(final_doc.get("created_at")),
                    "closed_at": _jsonable(final_doc.get("closed_at")),
                },
                indent=2,
            )
        )

    total_s = time.monotonic() - t_all
    print("\n=== TIMINGS ===")
    print(f"open session:               {timings.get('open_session', 0) * 1000:.0f} ms")
    print(f"synth user audio:           {timings.get('synth_user', 0) * 1000:.0f} ms")
    print(f"greeting + first watermark: {timings.get('greeting', 0) * 1000:.0f} ms")
    print(f"send user audio:            {timings.get('send_user', 0) * 1000:.0f} ms")
    print(f"bot reply + watermark:      {timings.get('reply', 0) * 1000:.0f} ms")
    print(f"time taken for everything:  {total_s * 1000:.0f} ms ({total_s:.2f} s)")

    ok = greeting_audio > 0 and reply_audio > 0
    if ok:
        print("\nPASS: bot greeted and replied with audio")
        return 0
    if greeting_audio == 0:
        print("\nFAIL: no greeting audio returned from agent")
    if reply_audio == 0:
        print("\nFAIL: no reply audio after user utterance")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
