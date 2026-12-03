"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { PipecatClient } from "@pipecat-ai/client-js";
import {
  PipecatClientAudio,
  PipecatClientProvider,
  usePipecatClient,
  usePipecatClientMicControl,
  usePipecatClientTransportState,
  usePipecatConversation,
  VoiceVisualizer,
} from "@pipecat-ai/client-react";
import {
  ProtobufFrameSerializer,
  WebSocketTransport,
} from "@pipecat-ai/websocket-transport";
import {
  BANK_HTTP,
  BROWSER_SAMPLE_RATE,
  eventsWsUrl,
  formatBits,
  voiceWsUrl,
} from "@/lib/config";

type Verdict = {
  type: string;
  call_id: string;
  window_idx?: number;
  verified?: boolean;
  bank_name?: string | null;
  score?: number;
  bits?: number[];
  path?: string;
  window_ms?: number;
  detect_ms?: number;
  ts?: number;
};

function createClient(): PipecatClient {
  return new PipecatClient({
    transport: new WebSocketTransport({
      serializer: new ProtobufFrameSerializer(),
      recorderSampleRate: BROWSER_SAMPLE_RATE,
      playerSampleRate: BROWSER_SAMPLE_RATE,
    }),
    enableMic: true,
    enableCam: false,
  });
}

function LabControls() {
  const client = usePipecatClient();
  const transport = usePipecatClientTransportState();
  const { enableMic } = usePipecatClientMicControl();
  const { messages } = usePipecatConversation();
  const [callId, setCallId] = useState<string | null>(null);
  const [bankName, setBankName] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [verdicts, setVerdicts] = useState<Verdict[]>([]);
  const [latest, setLatest] = useState<Verdict | null>(null);
  const [muted, setMuted] = useState(false);
  const eventsRef = useRef<WebSocket | null>(null);
  const live = transport === "connected" || transport === "ready";

  const disconnectEvents = useCallback(() => {
    if (eventsRef.current) {
      eventsRef.current.close();
      eventsRef.current = null;
    }
  }, []);

  const connectEvents = useCallback((id: string) => {
    disconnectEvents();
    const ws = new WebSocket(eventsWsUrl(id));
    eventsRef.current = ws;
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data)) as Verdict;
        if (msg.type === "verdict") {
          setLatest(msg);
          setVerdicts((prev) => [msg, ...prev].slice(0, 20));
        }
      } catch {
        /* ignore */
      }
    };
  }, [disconnectEvents]);

  useEffect(() => () => disconnectEvents(), [disconnectEvents]);

  const connect = useCallback(async () => {
    setError(null);
    setVerdicts([]);
    setLatest(null);
    try {
      const res = await fetch(`${BANK_HTTP}/sessions`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      if (!res.ok) {
        throw new Error(`Open session failed (${res.status})`);
      }
      const session = (await res.json()) as {
        call_id: string;
        bank_name: string;
      };
      setCallId(session.call_id);
      setBankName(session.bank_name);
      connectEvents(session.call_id);
      await client.connect({ wsUrl: voiceWsUrl(session.call_id) });
      setMuted(false);
      client.enableMic(true);
      enableMic(true);
    } catch (err) {
      setCallId(null);
      setBankName(null);
      setMuted(false);
      disconnectEvents();
      setError(err instanceof Error ? err.message : "Connect failed");
    }
  }, [client, connectEvents, disconnectEvents, enableMic]);

  const toggleMute = useCallback(() => {
    if (!live) return;
    const next = !muted;
    setMuted(next);
    client.enableMic(!next);
    enableMic(!next);
  }, [client, enableMic, live, muted]);

  const disconnect = useCallback(async () => {
    const id = callId;
    await client.disconnect();
    disconnectEvents();
    if (id) {
      try {
        await fetch(`${BANK_HTTP}/sessions/${encodeURIComponent(id)}/close`, {
          method: "POST",
        });
      } catch {
        /* ignore */
      }
    }
    setCallId(null);
    setBankName(null);
    setMuted(false);
  }, [callId, client, disconnectEvents]);

  const verdictLabel = latest?.verified
    ? `Verified: ${latest.bank_name ?? bankName ?? "bank"}`
    : latest
      ? "Unverified"
      : live
        ? "Listening for watermark…"
        : "—";

  return (
    <div className="layout">
      <header className="hero">
        <h1>Kavach POC</h1>
        <p className="muted">
          Bank writer · telephony detector · one temporary identity per call
        </p>
        <div className="actions">
          {!live ? (
            <button type="button" className="btn primary" onClick={() => void connect()}>
              Start call
            </button>
          ) : (
            <>
              <button type="button" className="btn danger" onClick={() => void disconnect()}>
                End call
              </button>
              <button
                type="button"
                className={`btn ${muted ? "muted-on" : "secondary"}`}
                onClick={toggleMute}
                aria-pressed={muted}
              >
                {muted ? "Unmute" : "Mute"}
              </button>
            </>
          )}
          <span className="pill">{transport}</span>
          {muted && live ? <span className="pill">mic off</span> : null}
          {callId ? <span className="pill">{callId.slice(0, 8)}…</span> : null}
        </div>
        {error ? <p className="error">{error}</p> : null}
      </header>

      <div className="grid">
        <section className="panel">
          <h2>Conversation</h2>
          <ul className="transcript">
            {messages.map((m, i) => (
              <li key={`${m.createdAt}-${i}`} className={m.role}>
                <strong>{m.role}:</strong>{" "}
                {m.parts.map((p, j) => (
                  <span key={j}>
                    {typeof p.text === "string" ? p.text : JSON.stringify(p.text)}
                  </span>
                ))}
              </li>
            ))}
          </ul>
          <VoiceVisualizer participantType="local" barColor="#60a5fa" backgroundColor="transparent" />
          <VoiceVisualizer participantType="bot" barColor="#34d399" backgroundColor="transparent" />
          <PipecatClientAudio />
        </section>

        <section className="panel">
          <h2>Provider verdict</h2>
          <p className={`verdict ${latest?.verified ? "ok" : "bad"}`}>{verdictLabel}</p>
          <p className="muted">
            Customer surface shows the bank name or nothing. Bits stay in debug.
          </p>
          <div className="debug">
            {latest ? (
              <p>
                score={(latest.score ?? 0).toFixed(3)} path={latest.path ?? "—"} window=
                {latest.window_idx ?? "—"} bits={formatBits(latest.bits ?? [])}
              </p>
            ) : (
              <p>No window scored yet (needs ~1 s of agent speech after G.711).</p>
            )}
            {verdicts.length > 0 ? (
              <table>
                <thead>
                  <tr>
                    <th>#</th>
                    <th>ok</th>
                    <th>score</th>
                    <th>bits</th>
                  </tr>
                </thead>
                <tbody>
                  {verdicts.map((v) => (
                    <tr key={`${v.window_idx}-${v.ts}`}>
                      <td>{v.window_idx}</td>
                      <td>{v.verified ? "yes" : "no"}</td>
                      <td>{(v.score ?? 0).toFixed(2)}</td>
                      <td>{formatBits(v.bits ?? []).slice(0, 16)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : null}
          </div>
        </section>
      </div>
    </div>
  );
}

export default function CallLab() {
  const [client, setClient] = useState<PipecatClient | null>(null);
  useEffect(() => {
    setClient(createClient());
  }, []);
  if (!client) {
    return (
      <div className="layout">
        <p className="muted">Loading call lab…</p>
      </div>
    );
  }
  return (
    <PipecatClientProvider client={client}>
      <LabControls />
    </PipecatClientProvider>
  );
}
