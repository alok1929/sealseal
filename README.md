# Kavach call-identity POC

One temporary 16-bit identity per call. The bank writer stamps that same value into every outbound chunk (~100 ms embeds). The telephony service detects on ~1 second windows and asks the registry for the bank name.

Default codec path is `identity` so the demo verifies reliably. Set `TELEPHONY_PATH=g711_alaw` to stress an A-law round trip (registry allows a small Hamming distance).

## Layout

| Dir | Role |
| --- | --- |
| `framewise-agent/` | Pipecat voice agent (STT / LLM / TTS) |
| `bank-server/` | Registry (MongoDB) + AudioSeal writer |
| `telephony-server/` | G.711 path + AudioSeal detector + registry client |
| `frontend/` | Next.js demo UI |
| `telephony-server/SPEC.md` | Provider-facing contract |

## Quick start

```bash
cp .env.example .env   # fill API keys
make deps              # venv + pip + npm
make dev               # mongo + all services
```

Open http://127.0.0.1:3000 → **Start call**.

```bash
make stop
make status
make health
```

Logs live under `.run/logs/`.

## Flow

1. Frontend `POST /sessions` on the bank server → one live `call_id` + secret bits `T` (bits stay server-side).
2. Browser connects to the agent WebSocket with that `call_id`.
3. Agent ships raw TTS PCM to `bank-server /v1/media/{call_id}`.
4. Bank embeds `T` on every 20 ms block and forwards to telephony.
5. Telephony applies G.711 A-law, returns audio for playback, scores each 1 s window, then `POST /sessions/{call_id}/resolve`.
6. UI shows **Verified: HDFC Bank** or **Unverified**.
7. End call closes the session; `T` dies.
