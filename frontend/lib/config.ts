export const BROWSER_SAMPLE_RATE = 16000;

export const BANK_HTTP =
  process.env.NEXT_PUBLIC_BANK_HTTP ?? "http://127.0.0.1:8781";
export const AGENT_WS =
  process.env.NEXT_PUBLIC_AGENT_WS ?? "ws://127.0.0.1:8780";
export const TELEPHONY_WS =
  process.env.NEXT_PUBLIC_TELEPHONY_WS ?? "ws://127.0.0.1:8782";

export function voiceWsUrl(callId: string): string {
  return `${AGENT_WS}/ws?call_id=${encodeURIComponent(callId)}`;
}

export function eventsWsUrl(callId: string): string {
  return `${TELEPHONY_WS}/v1/calls/${encodeURIComponent(callId)}/events`;
}

export function formatBits(bits: number[]): string {
  return bits.map((b) => (b ? "1" : "0")).join("");
}
