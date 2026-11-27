import { useCallback, useMemo, useState } from "react";
import { PipecatClient } from "@pipecat-ai/client-js";
import {
  PipecatClientProvider,
  PipecatClientAudio,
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
import { AudioSealPanel } from "./AudioSealPanel";
import { BROWSER_SAMPLE_RATE, voiceWsUrl } from "./telemetry";

function newCallId(): string {
  return crypto.randomUUID();
}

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
  const [error, setError] = useState<string | null>(null);
  const live = transport === "connected" || transport === "ready";

  const connect = useCallback(async () => {
    setError(null);
    const id = newCallId();
    setCallId(id);
    try {
      await client.connect({ wsUrl: voiceWsUrl(id) });
      client.enableMic(true);
      enableMic(true);
    } catch (err) {
      setCallId(null);
      setError(err instanceof Error ? err.message : "Connect failed");
    }
  }, [client, enableMic]);

  const disconnect = useCallback(async () => {
    await client.disconnect();
    setCallId(null);
  }, [client]);

  return (
  <div className="layout">
      <header className="hero">
        <h1>AudioSeal lab</h1>
        <p className="muted">Cartesia STT · Deepgram TTS · Pipecat · minimal stack</p>
        <div className="actions">
          {!live ? (
            <button type="button" className="btn primary" onClick={() => void connect()}>
              Start call
            </button>
          ) : (
            <button type="button" className="btn danger" onClick={() => void disconnect()}>
              End call
            </button>
          )}
          <span className="pill">{transport}</span>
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

        <AudioSealPanel callId={callId} live={live} />
      </div>
    </div>
  );
}

export default function App() {
  const client = useMemo(() => createClient(), []);
  return (
    <PipecatClientProvider client={client}>
      <LabControls />
    </PipecatClientProvider>
  );
}