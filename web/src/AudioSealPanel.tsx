import { useCallback, useEffect, useRef, useState } from "react";
import {
  audiosealLogsZipUrl,
  audiosealTelemetryWsUrl,
  postAudioSealNote,
  setAudioSealEnabled,
  formatBits,
  type AudioSealTelemetryBlock,
  type AudioSealTelemetryDetection,
  type AudioSealTelemetryMessage,
} from "./telemetry";

const MAX_DETECTION_ROWS = 40;

const MAX_COLUMNS = 240;
const RATIO_DB_MIN = -50;
const RATIO_DB_MAX = 0;
const REF_RATIO_DB = -25;

const TRACE_LABELS = [
  { key: "tts" as const, label: "TTS peak (shared)", color: "#94a3b8" },
  { key: "residual" as const, label: "Residual peak (shared)", color: "#f59e0b" },
  { key: "out" as const, label: "Output peak (shared)", color: "#34d399" },
  { key: "ratio" as const, label: "Residual / speech (dB)", color: "#a78bfa" },
] as const;

type TraceKey = (typeof TRACE_LABELS)[number]["key"];

type BlockColumn = {
  ampTts: number;
  ampResidual: number;
  ampOut: number;
  ratioDb: number | null;
  computeMs: number;
  sessionId: number;
  blockIdx: number;
  watermarking: boolean;
};

type TraceState = {
  columns: BlockColumn[];
  streamMarkers: { columnIndex: number; sessionId: number }[];
};

function emptyTraces(): TraceState {
  return { columns: [], streamMarkers: [] };
}

function pushBlock(state: TraceState, msg: AudioSealTelemetryBlock): TraceState {
  const next: BlockColumn = {
    ampTts: msg.amp_tts,
    ampResidual: msg.amp_residual,
    ampOut: msg.amp_out,
    ratioDb: msg.ratio_db,
    computeMs: msg.compute_ms,
    sessionId: msg.session_id,
    blockIdx: msg.block_idx,
    watermarking: msg.watermarking_enabled,
  };
  let columns = [...state.columns, next];
  let drop = 0;
  if (columns.length > MAX_COLUMNS) {
    drop = columns.length - MAX_COLUMNS;
    columns = columns.slice(drop);
  }
  const streamMarkers = state.streamMarkers
    .map((m) => ({ ...m, columnIndex: m.columnIndex - drop }))
    .filter((m) => m.columnIndex >= 0 && m.columnIndex <= columns.length);
  return { columns, streamMarkers };
}

function pushStreamBegin(state: TraceState, sessionId: number): TraceState {
  return {
    ...state,
    streamMarkers: [...state.streamMarkers, { columnIndex: state.columns.length, sessionId }],
  };
}

function sharedAmpScale(columns: BlockColumn[]): number {
  let peak = 1e-6;
  for (const c of columns) {
    peak = Math.max(peak, c.ampTts, c.ampResidual, c.ampOut);
  }
  return peak;
}

function startWindowStats(columns: BlockColumn[], sessionId: number) {
  const rows = columns.filter(
    (c) =>
      c.sessionId === sessionId &&
      c.watermarking &&
      c.blockIdx >= 0 &&
      c.blockIdx <= 4,
  );
  if (rows.length === 0) return null;
  const compute = rows.map((r) => r.computeMs);
  const ratios = rows.map((r) => r.ratioDb).filter((r): r is number => r !== null);
  return {
    computeMean: compute.reduce((a, b) => a + b, 0) / compute.length,
    computeMax: Math.max(...compute),
    ratioPeak: ratios.length ? Math.max(...ratios) : null,
    n: rows.length,
  };
}

function drawTraces(canvas: HTMLCanvasElement, state: TraceState, watermarkOn: boolean) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth;
  const h = canvas.clientHeight;
  if (w === 0 || h === 0) return;
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const { columns, streamMarkers } = state;
  const rowH = h / TRACE_LABELS.length;
  const gap = 6;
  const ampScale = sharedAmpScale(columns);
  const n = columns.length;
  const xFor = (idx: number) => (n <= 1 ? 0 : (idx / Math.max(n - 1, 1)) * w);

  for (const marker of streamMarkers) {
    if (marker.columnIndex >= n) continue;
    const x = xFor(marker.columnIndex);
    ctx.strokeStyle = "rgba(244, 114, 182, 0.85)";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, 0);
    ctx.lineTo(x, h);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  for (let i = 0; i < TRACE_LABELS.length; i += 1) {
    const { key, label, color } = TRACE_LABELS[i];
    const y0 = i * rowH;
    const plotTop = y0 + 16;
    const plotH = rowH - 16 - gap;
    const mid = plotTop + plotH / 2;

    ctx.fillStyle = "rgba(255,255,255,0.55)";
    ctx.font = "10px ui-monospace, monospace";
    ctx.fillText(label, 8, y0 + 11);

    ctx.strokeStyle = "rgba(255,255,255,0.12)";
    ctx.beginPath();
    ctx.moveTo(0, mid);
    ctx.lineTo(w, mid);
    ctx.stroke();

    if (key === "ratio") {
      const yForDb = (db: number) => {
        const t = (db - RATIO_DB_MIN) / (RATIO_DB_MAX - RATIO_DB_MIN);
        return mid - (t - 0.5) * plotH * 0.9;
      };
      ctx.strokeStyle = "rgba(167, 139, 250, 0.35)";
      ctx.setLineDash([2, 4]);
      const yRef = yForDb(REF_RATIO_DB);
      ctx.beginPath();
      ctx.moveTo(0, yRef);
      ctx.lineTo(w, yRef);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "rgba(255,255,255,0.35)";
      ctx.fillText("−25 dB", w - 44, yRef - 3);

      if (n >= 1) {
        ctx.strokeStyle = watermarkOn ? color : `${color}66`;
        ctx.lineWidth = 1.25;
        let started = false;
        ctx.beginPath();
        columns.forEach((col, idx) => {
          if (col.ratioDb === null) {
            started = false;
            return;
          }
          const x = xFor(idx);
          const y = yForDb(Math.max(RATIO_DB_MIN, Math.min(RATIO_DB_MAX, col.ratioDb)));
          if (!started) {
            ctx.moveTo(x, y);
            started = true;
          } else ctx.lineTo(x, y);
        });
        ctx.stroke();
      }
      continue;
    }

    if (n < 2) continue;
    const pick = (col: BlockColumn) =>
      key === "tts" ? col.ampTts : key === "residual" ? col.ampResidual : col.ampOut;

    ctx.strokeStyle = watermarkOn || key === "tts" ? color : `${color}66`;
    ctx.lineWidth = 1.25;
    ctx.beginPath();
    columns.forEach((col, idx) => {
      const x = xFor(idx);
      const y = mid - (pick(col) / ampScale) * (plotH * 0.45);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
}

type Props = { callId: string | null; live: boolean };

export function AudioSealPanel({ callId, live }: Props) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const tracesRef = useRef<TraceState>(emptyTraces());
  const [watermarkOn, setWatermarkOn] = useState(false);
  const [blockMs, setBlockMs] = useState(0);
  const [p50Ms, setP50Ms] = useState(0);
  const [p95Ms, setP95Ms] = useState(0);
  const [pending, setPending] = useState(0);
  const [connected, setConnected] = useState(false);
  const [toggling, setToggling] = useState(false);
  const [latestSessionId, setLatestSessionId] = useState(0);
  const [startStats, setStartStats] = useState<ReturnType<typeof startWindowStats>>(null);
  const [noteText, setNoteText] = useState("");
  const [lastNoteMs, setLastNoteMs] = useState<number | null>(null);
  const [detections, setDetections] = useState<AudioSealTelemetryDetection[]>([]);
  const [lastDetectMs, setLastDetectMs] = useState(0);
  const [embeddedMsg, setEmbeddedMsg] = useState<string | null>(null);
  const watermarkOnRef = useRef(watermarkOn);
  watermarkOnRef.current = watermarkOn;

  const refreshStartStats = useCallback((state: TraceState, sessionId: number) => {
    setStartStats(startWindowStats(state.columns, sessionId));
  }, []);

  const redraw = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    drawTraces(canvas, tracesRef.current, watermarkOnRef.current);
  }, []);

  useEffect(() => {
    redraw();
  }, [watermarkOn, redraw, startStats]);

  useEffect(() => {
    if (!callId || !live) {
      setConnected(false);
      tracesRef.current = emptyTraces();
      setStartStats(null);
      setLatestSessionId(0);
      setLastNoteMs(null);
      setDetections([]);
      setLastDetectMs(0);
      setEmbeddedMsg(null);
      return;
    }

    const ws = new WebSocket(audiosealTelemetryWsUrl(callId));
    ws.onopen = () => setConnected(true);
    ws.onclose = () => setConnected(false);
    ws.onerror = () => setConnected(false);
    ws.onmessage = (ev) => {
      let msg: AudioSealTelemetryMessage;
      try {
        msg = JSON.parse(String(ev.data)) as AudioSealTelemetryMessage;
      } catch {
        return;
      }
      if (msg.type === "hello" || msg.type === "toggle") {
        setWatermarkOn(msg.watermarking_enabled);
        return;
      }
      if (msg.type === "detection") {
        setDetections((prev) => {
          const next = [...prev, msg];
          return next.length > MAX_DETECTION_ROWS ? next.slice(-MAX_DETECTION_ROWS) : next;
        });
        setLastDetectMs(msg.detect_ms);
        if (msg.watermarking_enabled && msg.embedded_bits?.length) {
          setEmbeddedMsg(formatBits(msg.embedded_bits));
        } else if (!msg.watermarking_enabled) {
          setEmbeddedMsg(null);
        }
        return;
      }
      if (msg.type === "stream_begin") {
        tracesRef.current = pushStreamBegin(tracesRef.current, msg.session_id);
        setLatestSessionId(msg.session_id);
        redraw();
        return;
      }
      if (msg.type !== "block") return;
      tracesRef.current = pushBlock(tracesRef.current, msg);
      if (msg.session_id > 0) {
        setLatestSessionId(msg.session_id);
        refreshStartStats(tracesRef.current, msg.session_id);
      }
      setWatermarkOn(msg.watermarking_enabled);
      setBlockMs(msg.compute_ms || msg.watermark_ms);
      setP50Ms(msg.latency.p50_ms);
      setP95Ms(msg.latency.p95_ms);
      setPending(msg.pending_samples);
      redraw();
    };

    return () => ws.close();
  }, [callId, live, redraw, refreshStartStats]);

  const onToggle = useCallback(async () => {
    if (!callId || toggling) return;
    setToggling(true);
    try {
      const enabled = await setAudioSealEnabled(callId, !watermarkOn);
      setWatermarkOn(enabled);
    } finally {
      setToggling(false);
    }
  }, [callId, toggling, watermarkOn]);

  const onGlitch = useCallback(async () => {
    if (!callId) return;
    const extra = noteText.trim();
    const text = extra ? `glitch: ${extra}` : "glitch";
    try {
      const res = await postAudioSealNote(callId, text);
      setLastNoteMs(res.t_ms);
    } catch {
      /* ignore */
    }
  }, [callId, noteText]);

  const onDownload = useCallback(() => {
    if (!callId) return;
    window.location.assign(audiosealLogsZipUrl(callId));
  }, [callId]);

  return (
    <section className="panel">
      <header className="panel-head">
        <div>
          <h2>AudioSeal live</h2>
          <p className="muted">
            {callId
              ? `${callId.slice(0, 8)}… · ${connected ? "telemetry on" : "waiting…"}`
              : "Start a call to stream waveforms"}
          </p>
        </div>
        <button
          type="button"
          disabled={!callId || !live || toggling}
          onClick={() => void onToggle()}
          className={watermarkOn ? "btn on" : "btn off"}
        >
          {toggling ? "…" : watermarkOn ? "AudioSeal ON" : "AudioSeal OFF"}
        </button>
      </header>
      <canvas ref={canvasRef} className="wave-canvas wave-canvas-tall" />
      <dl className="stats stats-wide">
        <div>
          <dt>Block</dt>
          <dd>{blockMs.toFixed(1)} ms</dd>
        </div>
        <div>
          <dt>p50</dt>
          <dd>{p50Ms.toFixed(1)} ms</dd>
        </div>
        <div>
          <dt>p95</dt>
          <dd>{p95Ms.toFixed(1)} ms</dd>
        </div>
        <div>
          <dt>Pending</dt>
          <dd>{pending} smp</dd>
        </div>
        <div>
          <dt>Blk 0–4 avg</dt>
          <dd>{startStats ? `${startStats.computeMean.toFixed(1)} ms` : "—"}</dd>
        </div>
        <div>
          <dt>Blk 0–4 max</dt>
          <dd>{startStats ? `${startStats.computeMax.toFixed(1)} ms` : "—"}</dd>
        </div>
        <div>
          <dt>Blk 0–4 ratio</dt>
          <dd>
            {startStats?.ratioPeak != null ? `${startStats.ratioPeak.toFixed(1)} dB` : "—"}
          </dd>
        </div>
        <div>
          <dt>Session</dt>
          <dd>{latestSessionId > 0 ? `#${latestSessionId}` : "—"}</dd>
        </div>
      </dl>
      <div className="detector-block">
        <h3>Detector (per TTS block)</h3>
        <p className="muted detector-idle">
          Background scan on outbound TTS (runs with watermarking on or off).
        </p>
        {detections.length === 0 ? (
          <p className="muted detector-idle">Waiting for TTS audio…</p>
        ) : (
          <>
            <dl className="stats detector-stats">
              <div>
                <dt>Last detect</dt>
                <dd>{lastDetectMs.toFixed(1)} ms</dd>
              </div>
              <div>
                <dt>{watermarkOn ? "Embedded msg" : "Seal"}</dt>
                <dd className="bits">{watermarkOn ? embeddedMsg ?? "—" : "OFF"}</dd>
              </div>
              <div>
                <dt>Chunks</dt>
                <dd>{detections.length}</dd>
              </div>
            </dl>
            <div className="detector-scroll">
              <table className="detector-table">
                <thead>
                  <tr>
                    <th>Sess</th>
                    <th>Blk</th>
                    <th>P(wm)</th>
                    <th>Detected bits</th>
                    <th>Match</th>
                    <th>ms</th>
                  </tr>
                </thead>
                <tbody>
                  {[...detections].reverse().map((row) => (
                    <tr
                      key={`${row.session_id}-${row.block_idx}-${row.ts}`}
                      className={
                        row.watermarking_enabled && row.detect_prob >= 0.5
                          ? row.message_match === true
                            ? "match-ok"
                            : row.message_match === false
                              ? "match-bad"
                              : "match-warn"
                          : !row.watermarking_enabled && row.detect_prob >= 0.5
                            ? "match-bad"
                            : ""
                      }
                    >
                      <td>{row.session_id}</td>
                      <td>{row.block_idx}</td>
                      <td>{(row.detect_prob * 100).toFixed(0)}%</td>
                      <td className="bits">{formatBits(row.message_bits)}</td>
                      <td>
                        {row.message_match === true
                          ? "✓"
                          : row.message_match === false
                            ? "≠"
                            : "—"}
                      </td>
                      <td>{row.detect_ms.toFixed(1)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
      <div className="note-row">
        <input
          type="text"
          className="note-input"
          placeholder="Optional note (e.g. word count)"
          value={noteText}
          onChange={(e) => setNoteText(e.target.value)}
          disabled={!callId || !live}
        />
        <button
          type="button"
          className="btn off"
          disabled={!callId || !live}
          onClick={() => void onGlitch()}
        >
          Glitch here
        </button>
        <button
          type="button"
          className="btn off"
          disabled={!callId}
          onClick={onDownload}
        >
          Download logs
        </button>
      </div>
      {lastNoteMs != null ? (
        <p className="hint">Last note at t={lastNoteMs.toFixed(0)} ms (call timeline)</p>
      ) : (
        <p className="hint">
          Pink line = stream_begin. Shared amplitude scale; ratio −50…0 dB. Logs under
          audioseal-lab/logs/audioseal/.
        </p>
      )}
    </section>
  );
}