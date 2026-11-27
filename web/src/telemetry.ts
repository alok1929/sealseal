export type AudioSealTelemetryBlock = {
  type: "block";
  call_id: string;
  ts: number;
  sample_rate: number;
  watermarking_enabled: boolean;
  watermark_ms: number;
  compute_ms: number;
  pending_samples: number;
  bot_speaking: boolean;
  latency: { last_ms: number; p50_ms: number; p95_ms: number };
  session_id: number;
  block_idx: number;
  ratio_db: number | null;
  amp_tts: number;
  amp_residual: number;
  amp_out: number;
};

export type AudioSealTelemetryStreamBegin = {
  type: "stream_begin";
  call_id: string;
  session_id: number;
  t_ms: number;
  ts: number;
};

export type AudioSealTelemetryHello = {
  type: "hello";
  call_id: string;
  watermarking_enabled: boolean;
  ts: number;
};

export type AudioSealTelemetryToggle = {
  type: "toggle";
  call_id: string;
  watermarking_enabled: boolean;
  ts: number;
};

export type AudioSealTelemetryDetection = {
  type: "detection";
  call_id: string;
  session_id: number;
  block_idx: number;
  sample_rate: number;
  watermarking_enabled: boolean;
  detect_prob: number;
  message_bits: number[];
  embedded_bits: number[] | null;
  message_match: boolean | null;
  detect_ms: number;
  t_ms: number;
  ts: number;
};

export type AudioSealTelemetryMessage =
  | AudioSealTelemetryBlock
  | AudioSealTelemetryStreamBegin
  | AudioSealTelemetryHello
  | AudioSealTelemetryToggle
  | AudioSealTelemetryDetection;

export function formatBits(bits: number[]): string {
  return bits.map((b) => (b ? "1" : "0")).join("");
}

export function audiosealTelemetryWsUrl(callId: string): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/audioseal/telemetry?call_id=${encodeURIComponent(callId)}`;
}

export async function setAudioSealEnabled(callId: string, enabled: boolean): Promise<boolean> {
  const res = await fetch("/audioseal/toggle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ call_id: callId, enabled }),
  });
  if (!res.ok) throw new Error(`Toggle failed (${res.status})`);
  const body = (await res.json()) as { enabled: boolean };
  return body.enabled;
}

export async function postAudioSealNote(
  callId: string,
  text: string,
): Promise<{ t_ms: number }> {
  const res = await fetch("/audioseal/note", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ call_id: callId, text }),
  });
  if (!res.ok) throw new Error(`Note failed (${res.status})`);
  return (await res.json()) as { t_ms: number };
}

export function audiosealLogsZipUrl(callId: string): string {
  return `/audioseal/logs/${encodeURIComponent(callId)}.zip`;
}

export const BROWSER_SAMPLE_RATE = 16000;

export function voiceWsUrl(callId: string): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}/ws?call_id=${encodeURIComponent(callId)}`;
}