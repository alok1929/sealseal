# Telephony service specification (POC)

This document describes the provider-facing contract implemented by `telephony-server/`.
SIP and RTP are out of scope for the POC. Everything after the audio is in hand matches
what a production detector service should do.

## Roles

- **Telephony service** owns the call media path after the bank trunk, runs the codec
  simulation (or real codec), detects the watermark, and asks the registry who that call is.
- **Registry** (bank / regulator server) owns sessions and bank names. The telephony
  service never keeps a local bit→bank table.

## Call leg

A call leg is identified by the provider’s `call_id`.

| Field | Type | Notes |
| --- | --- | --- |
| `call_id` | string | Opaque; same id the bank used when opening the registry session |
| `sample_rate` | int | PCM sample rate into the detector path (POC: 16000) |
| `path` | string | Named codec path (POC default: `identity`; set `g711_alaw` for PSTN stress) |

In production the provider already has `call_id` from call setup. The POC bank server
forwards media under the same id.

## Media input

- Encoding: little-endian signed 16-bit PCM, mono
- Transport (POC): WebSocket `GET /v1/media/{call_id}?sample_rate=16000&path=g711_alaw`
- Binary frames: PCM chunks of any length
- Text frames (JSON):
  - `{"type":"flush"}` — end of an agent utterance (optional)
  - `{"type":"end"}` — call teardown

The service applies the named path to each chunk and **immediately** echoes the
post-path PCM on the same socket so playback is not held for detection.

### Named paths (POC)

| `path` | Behavior |
| --- | --- |
| `identity` | No transform (default for reliable demo) |
| `g711_alaw` | 16 kHz → 8 kHz → G.711 A-law encode/decode → 16 kHz |

Additional paths (AMR-NB, AMR-WB, EVS) slot in under new names without changing the
resolve API.

## Detection decision

- Buffer post-path samples until one full window is ready.
- Default window: **16000 samples (1.0 s at 16 kHz)**.
- One forward pass of `audioseal_detector_16bits` produces:
  - `score` ∈ [0, 1] — presence probability
  - `bits` — length-16 list of `{0,1}`
- Partial windows are not scored. The next window starts fresh after each decision.

## Registry calls

Base URL is the registry (`REGISTRY_BASE_URL`, POC: bank-server).

### Resolve (required)

```
POST /sessions/{call_id}/resolve
Content-Type: application/json

{
  "bits": [0, 1, ... 16 values],
  "score": 0.87,
  "window_ms": 1000.0,
  "path": "g711_alaw"
}
```

Success body:

```json
{ "verified": true, "bank_name": "HDFC Bank", "bank_id": "hdfc-card-alert" }
```

or

```json
{ "verified": false, "reason": "mismatch" }
```

Rules for the telephony service:

- Always send `call_id` + `bits` + `score` together.
- Do not map bits to a bank locally.
- On registry timeout/error, treat the window as unverified and do not stall media.

The registry compares decoded bits to the live session value with a small Hamming
tolerance (POC default ≤ 3) because G.711 often flips a few payload bits. Exact
equality is not required.

### Exception report (when mark is absent)

```
POST /sessions/{call_id}/exception
Content-Type: application/json

{
  "score": 0.12,
  "bits": [0, 1, ...],
  "calling": optional,
  "called": optional
}
```

File when `score` is below the operating threshold (POC: 0.5) after a resolve that did
not verify. Include time via server clock; the registry stores `at`.

## Handset / UI contract

Surfaces that the callee (or a demo UI) may see:

- **Verified** + bank display name, or
- **Unverified** / nothing

Never expose raw watermark bits on the customer-facing surface. A debug channel may
show `score`, `bits`, and `path` for lab use only.

## Events (POC demo)

```
GET /v1/calls/{call_id}/events   (WebSocket)
```

Pushes JSON messages:

```json
{
  "type": "verdict",
  "call_id": "...",
  "window_idx": 0,
  "verified": true,
  "bank_name": "HDFC Bank",
  "score": 0.87,
  "bits": [0, 1, ...],
  "path": "g711_alaw",
  "window_ms": 1000.0,
  "detect_ms": 12.3,
  "ts": 1710000000.0
}
```

## Session lifetime

- The registry opens the session (one temporary 16-bit value `T`) before media starts.
- Multiple windows may resolve against the same live session; `T` does not change.
- Hangup closes the session; `T` is then dead and must not verify later calls.

## Out of scope for this POC

- SIP / RTP / SDP
- Mutual TLS and provider credentials (add before any shared deployment)
- EVS / AMR codecs (path names reserved)
- Threshold calibration on live Indian trunks
