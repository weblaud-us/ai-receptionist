/**
 * What the visitor actually heard of Ava (2026-12-04).
 *
 * The server's numbers can't hear the call. When Ava's audio arrives late (a freeze on the server, jitter or loss
 * on the way), the browser fills the gap with sound it invents ("concealment") or speeds up and slows down her voice
 * to catch up ("time-stretching"). Both sound distorted or robotic. This reads the WebRTC stats of Ava's voice track
 * every 2 s and sends a running summary to the agent on the `laudline.listener_stats` text stream every 15 s and at
 * hang-up; the call record keeps it (AI-receptionist-1/agent/listener_stats.py). Numbers only, nothing about the
 * visitor. The console prints the summary too (`[talk] listener audio …`).
 */
import type { RemoteTrack, Room } from 'livekit-client';

export const LISTENER_STATS_TOPIC = 'laudline.listener_stats';
const SAMPLE_MS = 2_000;
const SEND_MS = 15_000;
const BAD_WINDOW_PCT = 2; // a 2-s window where more of the audio than this was invented or stretched
const MAX_WINDOWS = 20;

interface Totals {
  samples: number;
  concealed: number;
  silentConcealed: number;
  inserted: number;
  removed: number;
  lost: number;
  received: number;
  concealmentEvents: number;
  bufferDelay: number;
  bufferEmitted: number;
}

interface Window {
  at: number; // epoch seconds
  concealed: number;
  stretched: number;
}

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0);
const pct = (part: number, whole: number): number => (whole > 0 ? Math.round((1000 * part) / whole) / 10 : 0);

const totalsOf = (s: Record<string, unknown>): Totals => ({
  samples: num(s.totalSamplesReceived),
  concealed: num(s.concealedSamples),
  silentConcealed: num(s.silentConcealedSamples),
  inserted: num(s.insertedSamplesForDeceleration),
  removed: num(s.removedSamplesForAcceleration),
  lost: num(s.packetsLost),
  received: num(s.packetsReceived),
  concealmentEvents: num(s.concealmentEvents),
  bufferDelay: num(s.jitterBufferDelay),
  bufferEmitted: num(s.jitterBufferEmittedCount),
});

export class ListenerStats {
  private sampleTimer = 0;
  private sendTimer = 0;
  private first: Totals | null = null;
  private last: Totals | null = null;
  private startedAt = 0;
  private jitterMaxMs = 0;
  private windows: Window[] = [];
  private worst: Window | null = null;
  private stopped = false;
  private sent = false;

  constructor(
    private readonly room: Room,
    private readonly track: RemoteTrack,
  ) {}

  start(): void {
    this.startedAt = Date.now();
    void this.sample();
    this.sampleTimer = window.setInterval(() => void this.sample(), SAMPLE_MS);
    this.sendTimer = window.setInterval(() => void this.send(false), SEND_MS);
  }

  /** Stop sampling and send the final summary (best effort: the room may already be closing). */
  async stop(): Promise<void> {
    if (this.stopped) return;
    this.stopped = true;
    window.clearInterval(this.sampleTimer);
    window.clearInterval(this.sendTimer);
    await this.sample();
    await this.send(true);
  }

  private async sample(): Promise<void> {
    const found: { stats: Record<string, unknown> | null } = { stats: null };
    try {
      const report = await this.track.getRTCStatsReport();
      report?.forEach((s: Record<string, unknown>) => {
        if (s.type === 'inbound-rtp' && s.kind === 'audio') found.stats = s;
      });
    } catch {
      return;
    }
    const inbound = found.stats;
    if (!inbound) return;
    const now = totalsOf(inbound);
    this.jitterMaxMs = Math.max(this.jitterMaxMs, Math.round(num(inbound.jitter) * 1000));
    if (this.last) {
      const samples = now.samples - this.last.samples;
      if (samples > 0) {
        const audible = now.concealed - now.silentConcealed - (this.last.concealed - this.last.silentConcealed);
        const stretched = now.inserted + now.removed - (this.last.inserted + this.last.removed);
        const w: Window = { at: Date.now() / 1000, concealed: pct(audible, samples), stretched: pct(stretched, samples) };
        if (w.concealed + w.stretched > BAD_WINDOW_PCT) {
          this.windows.push(w);
          if (this.windows.length > MAX_WINDOWS) this.windows.shift();
        }
        if (!this.worst || w.concealed + w.stretched > this.worst.concealed + this.worst.stretched) this.worst = w;
      }
    }
    this.first ??= now;
    this.last = now;
  }

  summary(final: boolean): Record<string, unknown> | null {
    const a = this.first;
    const b = this.last;
    if (!a || !b) return null;
    const samples = b.samples - a.samples;
    const packets = b.received - a.received + (b.lost - a.lost);
    const emitted = b.bufferEmitted - a.bufferEmitted;
    return {
      v: 1,
      concealed_pct: pct(b.concealed - b.silentConcealed - (a.concealed - a.silentConcealed), samples),
      stretched_pct: pct(b.inserted + b.removed - (a.inserted + a.removed), samples),
      loss_pct: pct(b.lost - a.lost, packets),
      jitter_ms_max: this.jitterMaxMs,
      buffer_ms_avg: emitted > 0 ? Math.round((1000 * (b.bufferDelay - a.bufferDelay)) / emitted) : 0,
      concealment_events: b.concealmentEvents - a.concealmentEvents,
      listened_s: Math.round((Date.now() - this.startedAt) / 100) / 10,
      bad_windows: this.windows.map((w) => [Math.round(w.at * 10) / 10, w.concealed, w.stretched]),
      worst: this.worst
        ? { at: Math.round(this.worst.at * 10) / 10, concealed_pct: this.worst.concealed, stretched_pct: this.worst.stretched }
        : null,
      final,
    };
  }

  private async send(final: boolean): Promise<void> {
    const summary = this.summary(final);
    if (!summary) return;
    if (final) console.info('[talk] listener audio', summary);
    try {
      await this.room.localParticipant.sendText(JSON.stringify(summary), { topic: LISTENER_STATS_TOPIC });
      if (!this.sent) console.info('[talk] listener audio sent to Ava', summary);
      this.sent = true;
    } catch (e) {
      // The room is closing (the last summary sent is what the call keeps), or sending isn't working: say so.
      if (!final) console.warn('[talk] listener audio not sent', e);
    }
  }
}
