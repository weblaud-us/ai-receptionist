/**
 * Real sample-call audio, when it has been rendered (AI-receptionist-1/scripts/render_sample_calls.py
 * writes public/audio/<id>-<region>.mp3 and recordings/<id>-<region>.json). A recorded call plays
 * the file, and its transcript moves to the recording's real timing. Without a recording a call keeps
 * its scripted timing and the simulated clock.
 *
 * A recording is matched to its script by line count only, so re-render after changing any line in
 * scenarios.ts: otherwise the old audio plays under the new transcript.
 */
import type { CallScript } from './scenarios';
import type { Region } from './regions';

interface Timing {
  duration: number;
  /** Start of each transcript line, in seconds. */
  at: number[];
  /** File name in public/audio/. */
  audio: string;
}

const files = import.meta.glob<Timing>('./recordings/*.json', { eager: true, import: 'default' });
const TIMINGS: Record<string, Timing> = Object.fromEntries(
  Object.entries(files).map(([path, t]) => [path.replace(/^.*\/|\.json$/g, ''), t]),
);

export function withRecording(id: string, region: Region, script: CallScript): CallScript {
  const timing = TIMINGS[`${id}-${region}`];
  if (script.audio || !timing || timing.at.length !== script.lines.length) return script;
  const round = (t: number) => Math.max(0, Math.round(t * 10) / 10);
  return {
    ...script,
    audio: `/audio/${timing.audio}`,
    duration: Math.ceil(timing.duration),
    lines: script.lines.map((l, i) => ({ ...l, at: round(timing.at[i]) })),
  };
}
