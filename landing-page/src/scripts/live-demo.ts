/**
 * "Talk to Ava" (LiveDemo.astro, in the hero): Google sign-in → tap → Ava answers at once, and a live call with
 * the demo practice carries on from there.
 *
 * - Sign-in like LinkedIn (Google One Tap, 2026-12-04): Google Identity Services loads once the page has finished
 *   loading and the browser is idle, or at once when the visitor reaches for it first. A returning visitor is
 *   signed in automatically (auto_select); others get "Continue as …". The credential (a one-hour ID token) is kept
 *   in memory only and sent to POST /public/web-demo/start, which records the lead and returns a LiveKit token.
 *   A sign-in from the panel (its Google button, or One Tap after tapping the orb or a chip) starts the call at
 *   once; the page-load prompt and the automatic sign-in only arm the orb.
 * - Ready before the tap: once signed in, livekit-client is imported, the connection to LiveKit is prepared and
 *   the demo practice's greeting (the same audio the agent would play, GET /public/web-demo/config) is decoded.
 * - Instant opening: on tap the greeting plays from the browser at once, while the mic, /start and the LiveKit
 *   connection run behind it. /start sends the agent in straight away (the API dispatches it) and tells it the
 *   greeting was played, so it doesn't say it again. The mic is published when the greeting ends: no echo of the
 *   greeting reaches Ava, and the visitor can't talk over those ~3 s. Without a greeting (none rendered yet, or
 *   the browser blocked the sound) Ava greets from the call, as before.
 * - States follow the agent's own `lk.agent.state` (listening / thinking / speaking). The transcript is
 *   LiveKit's `lk.transcription` text streams, written with textContent (never HTML).
 * - The orb follows the audio level (Web Audio analysers on the greeting, the agent's voice and the microphone);
 *   with reduced motion it only changes colour.
 * - If the browser blocks playback (autoplay rules), the orb asks for a tap and that tap turns the sound on
 *   instead of ending the call. If no agent joins the room, the call ends with a message rather than leaving the
 *   visitor in silence.
 * - "What Ava is doing" is the agent's `laudline.activity` text stream (AI-receptionist-1/agent/activity.py):
 *   one JSON event per tool step, updated in place by id (running → done / failed / alert).
 * - The "Try saying" chips put the line to say under the orb; before a call they also start one
 *   (or, signed out, point at the Google button).
 * - A microphone the browser hasn't been allowed yet is asked for before the demo session starts (mic.ts), so a
 *   blocked microphone never spends a session or sends Ava into an empty room. Already allowed, it opens alongside.
 * - The console shows how long each step took (`[talk] …`), for tests of the opening.
 * - Ava's audio is played with a 0.2 s buffer (AGENT_AUDIO_BUFFER_MS), so the server's short pauses aren't heard.
 * - What the visitor actually heard (listener-stats.ts): invented or stretched audio, loss and jitter on Ava's voice,
 *   sent to the agent every 15 s and at hang-up for the call record.
 */
import type { LocalAudioTrack, RemoteTrack, Room } from 'livekit-client';
import { ListenerStats } from './listener-stats';
import { acquireMic, micMessage, stopTrack } from './mic';
import { currentRegion } from './region';

type State = 'signed-out' | 'ready' | 'connecting' | 'listening' | 'thinking' | 'speaking' | 'ending' | 'ended';
type LiveKit = typeof import('livekit-client');

const LABEL: Record<State, string> = {
  'signed-out': 'Sign in to talk',
  ready: 'Tap to talk',
  connecting: 'Connecting…',
  listening: 'Listening…',
  thinking: 'Thinking…',
  speaking: 'Speaking…',
  ending: 'Ending…',
  ended: 'Talk again',
};
const IN_CALL: State[] = ['connecting', 'listening', 'thinking', 'speaking', 'ending'];
const AGENT_STATES: Record<string, State> = { listening: 'listening', thinking: 'thinking', speaking: 'speaking' };
const CREDENTIAL_MAX_AGE_MS = 50 * 60_000; // Google ID tokens last an hour
const AGENT_JOIN_TIMEOUT_MS = 15_000; // the agent is normally in the room before the visitor
const WARM_UP_WAIT_MS = 1_200; // a tap right after sign-in waits this long, at most, for the greeting
const AGENT_VOICE_TRACK = 'roomio_audio'; // the agent's speech (its other audio track is background sound)
// Audio the browser keeps in hand before playing Ava (2026-12-05). The server's virtual CPUs are paused by its host
// for up to ~150 ms at a time; without this margin each pause is a gap the browser fills with invented, distorted
// sound. Costs about this much extra delay before each reply. Browsers without the setting ignore it.
const AGENT_AUDIO_BUFFER_MS = 200;
const GIS_SRC = 'https://accounts.google.com/gsi/client';

interface StartResponse {
  token: string;
  url: string;
  room: string;
  max_seconds: number;
  practice_name: string;
  agent_name: string;
  first_name: string;
  lead_practice_name: string;
}

interface DemoConfig {
  livekit_url?: string;
  max_seconds?: number;
  /** Per region: the greeting the agent would play (same words and voice), pre-rendered. */
  greetings?: Record<string, { key: string; text: string; url: string }>;
}

interface Greeting {
  key: string;
  text: string;
  buffer: AudioBuffer;
}

interface GoogleId {
  initialize(opts: Record<string, unknown>): void;
  renderButton(el: HTMLElement, opts: Record<string, unknown>): void;
  prompt(): void;
}

/** One step from agent/activity.py. */
interface Activity {
  id: string;
  label: string;
  status: 'running' | 'done' | 'failed' | 'alert';
  detail?: string;
}
declare global {
  interface Window {
    google?: { accounts: { id: GoogleId } };
  }
}

const fmt = (s: number) => `${Math.floor(s / 60)}:${String(Math.max(0, Math.floor(s % 60))).padStart(2, '0')}`;
const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function loadScript(src: string): Promise<void> {
  return new Promise((resolve, reject) => {
    if (window.google?.accounts?.id) return resolve();
    const el = document.createElement('script');
    el.src = src;
    el.async = true;
    el.onload = () => resolve();
    el.onerror = () => reject(new Error('script failed'));
    document.head.appendChild(el);
  });
}

/** The given name from a Google ID token, for a friendlier status line (display only; the server verifies). */
function givenName(credential: string): string {
  try {
    const b64 = credential.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const bytes = Uint8Array.from(atob(b64.padEnd(Math.ceil(b64.length / 4) * 4, '=')), (c) => c.charCodeAt(0));
    const json = JSON.parse(new TextDecoder().decode(bytes)) as { given_name?: string; name?: string };
    return (json.given_name || json.name?.split(' ')[0] || '').slice(0, 40);
  } catch {
    return '';
  }
}

function attribution() {
  const q = new URLSearchParams(location.search);
  return {
    page: location.pathname.slice(0, 120),
    referrer: document.referrer.slice(0, 200),
    utm_source: (q.get('utm_source') ?? '').slice(0, 80),
    utm_medium: (q.get('utm_medium') ?? '').slice(0, 80),
    utm_campaign: (q.get('utm_campaign') ?? '').slice(0, 80),
  };
}

/** True when the browser already lets this page use the microphone (no prompt will appear). */
async function micAllowed(): Promise<boolean> {
  try {
    const status = await navigator.permissions?.query({ name: 'microphone' as PermissionName });
    return status?.state === 'granted';
  } catch {
    return false; // Firefox and older Safari can't say: ask first, as before
  }
}

export function initLiveDemo() {
  const root = document.querySelector<HTMLElement>('[data-live-demo]');
  if (!root) return;
  const api = root.dataset.api ?? '';
  const clientId = root.dataset.clientId ?? '';
  const $ = <T extends HTMLElement>(sel: string) => root.querySelector<T>(sel)!;
  const orb = $<HTMLButtonElement>('[data-ld-orb]');
  const label = $('[data-ld-label]');
  const status = $('[data-ld-status]');
  const timer = $('[data-ld-timer]');
  const signin = $('[data-ld-signin]');
  const endBtn = $<HTMLButtonElement>('[data-ld-end]');
  const error = $('[data-ld-error]');
  const log = $<HTMLOListElement>('[data-ld-log]');
  const after = $('[data-ld-after]');
  const again = $<HTMLButtonElement>('[data-ld-again]');
  const practiceForm = $<HTMLFormElement>('[data-ld-practice]');
  const saved = $('[data-ld-saved]');
  const audioBox = $('[data-ld-audio]');
  const cue = $('[data-ld-cue]');
  const panes = $('[data-ld-panes]');
  const acts = $<HTMLOListElement>('[data-ld-acts]');
  const roles = Array.from(root.querySelectorAll<HTMLButtonElement>('[data-ld-role]'));
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  let state: State = 'signed-out';
  let credential = '';
  let credentialAt = 0;
  let firstName = '';
  let room: Room | null = null;
  let mic: LocalAudioTrack | MediaStreamTrack | null = null;
  let micPublished = false;
  let audioCtx: AudioContext | null = null;
  let agentAnalyser: AnalyserNode | null = null;
  let micAnalyser: AnalyserNode | null = null;
  let greetingAnalyser: AnalyserNode | null = null;
  let raf = 0;
  let countdown = 0;
  let deadline = 0;
  let maxSeconds = 180;
  let soundBlocked = false;
  let joinTimer = 0;
  let signInReady = false;
  /** The visitor tapped while signed out (or with an expired sign-in): start as soon as the sign-in returns. */
  let pendingStart = false;
  /** One Google setup at a time: the idle load and an early tap must not add the script twice. */
  let signInSetup: Promise<void> | null = null;
  // Ready before the tap
  let lk: LiveKit | null = null;
  let config: DemoConfig | null = null;
  let greeting: Greeting | null = null;
  let preparedRoom: Room | null = null;
  let warming: Promise<void> | null = null;
  // The opening this call
  let greetingSource: AudioBufferSourceNode | null = null;
  let greetingPlaying = false;
  let agentJoined = false;
  let listener: ListenerStats | null = null;
  let t0 = 0;
  const segments = new Map<string, HTMLLIElement>();
  const steps = new Map<string, HTMLLIElement>();

  /** `[talk] greeting 40 ms`: how long each step of the opening took, for tests. */
  const mark = (step: string) => {
    if (t0) console.info(`[talk] ${step} ${Math.round(performance.now() - t0)} ms`);
  };

  const setState = (next: State) => {
    state = next;
    root.dataset.state = next;
    label.textContent = soundBlocked && IN_CALL.includes(next) && next !== 'ending' ? 'Tap for sound' : LABEL[next];
    // Signed out, the orb still works: it points at the Google button rather than doing nothing.
    orb.disabled = next === 'connecting' || next === 'ending';
    orb.setAttribute('aria-label', next === 'ready' || next === 'ended' ? 'Start the demo call'
      : next === 'signed-out' ? 'Sign in with Google to talk' : IN_CALL.includes(next) ? `Call in progress: ${LABEL[next]}` : LABEL[next]);
    endBtn.hidden = !IN_CALL.includes(next) || next === 'ending';
    signin.hidden = next !== 'signed-out';
    after.hidden = next !== 'ended';
  };

  const say = (text: string) => (status.textContent = text);
  const showError = (text: string) => {
    error.textContent = text;
    error.classList.toggle('hidden', !text);
  };

  /** Inside a tap: create or resume the audio context, which browsers only allow from a user gesture. */
  const unlockAudio = () => {
    try {
      audioCtx ??= new AudioContext();
      return audioCtx.resume();
    } catch {
      return Promise.resolve();
    }
  };

  // ── Ready before the tap ──────────────────────────────────────────────
  const loadGreeting = async () => {
    const g = config?.greetings?.[currentRegion()];
    if (!g) {
      greeting = null;
      return;
    }
    if (greeting?.key === g.key) return;
    try {
      const res = await fetch(new URL(g.url, api).toString());
      if (!res.ok) throw new Error(String(res.status));
      // An offline context decodes without needing a user gesture; the buffer plays in any context.
      const buffer = await new OfflineAudioContext(1, 1, 24_000).decodeAudioData(await res.arrayBuffer());
      greeting = { key: g.key, text: g.text, buffer };
    } catch {
      greeting = null; // Ava greets from the call instead
    }
  };

  /** Signed in: import LiveKit, prepare the connection, fetch the greeting. Safe to call again. */
  const warmUp = () => (warming ??= (async () => {
    try {
      lk ??= await import('livekit-client');
    } catch {
      /* imported again on the tap */
    }
    try {
      const res = await fetch(`${api}/public/web-demo/config`);
      config = res.ok ? ((await res.json()) as DemoConfig) : null;
    } catch {
      config = null;
    }
    if (config?.max_seconds) {
      maxSeconds = config.max_seconds;
      if (!IN_CALL.includes(state)) timer.textContent = fmt(maxSeconds);
    }
    if (lk && config?.livekit_url && !preparedRoom) {
      const r = new lk.Room({ audioCaptureDefaults: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      preparedRoom = r;
      void r.prepareConnection(config.livekit_url).catch(() => undefined); // DNS, TLS and the nearest region, now
    }
    await loadGreeting();
  })().finally(() => {
    warming = null;
  }));

  // ── Google sign-in ────────────────────────────────────────────────────
  const onCredential = (c: string, selectBy: string) => {
    credential = c;
    credentialAt = Date.now();
    firstName = givenName(c);
    showError('');
    // From the panel (its button, or One Tap after a tap on the orb): the visitor asked to talk. Start now.
    const fromPanel = pendingStart || selectBy.startsWith('btn');
    pendingStart = false;
    void warmUp();
    if (fromPanel && !IN_CALL.includes(state)) {
      void start();
      return;
    }
    if (!IN_CALL.includes(state)) {
      setState('ready');
      say(`${firstName ? `Thanks, ${firstName}. ` : ''}Tap the button and Ava answers straight away.`);
    }
  };

  const setupSignIn = async () => {
    try {
      await loadScript(GIS_SRC);
    } catch {
      signInSetup = null; // a later tap tries again
      showError("Google sign-in didn't load. Check your connection or ad blocker, then reload the page.");
      return;
    }
    const gid = window.google!.accounts.id;
    gid.initialize({
      client_id: clientId,
      callback: (r: { credential?: string; select_by?: string }) => r.credential && onCredential(r.credential, r.select_by ?? ''),
      // Like LinkedIn: a visitor who signed in here before is signed in again without a click.
      auto_select: true,
      cancel_on_tap_outside: true,
      context: 'signin',
      ux_mode: 'popup',
      itp_support: true,
      use_fedcm_for_prompt: true,
      use_fedcm_for_button: true,
    });
    gid.renderButton(signin, { type: 'standard', theme: 'filled_black', size: 'large', text: 'continue_with', shape: 'rectangular', width: 260 });
    signInReady = true;
    if (!credential) promptSignIn();
  };
  const ensureSignIn = () => (signInSetup ??= setupSignIn());

  /** Google One Tap: automatic for a returning visitor, "Continue as …" for the rest. */
  const promptSignIn = () => {
    try {
      window.google?.accounts.id.prompt();
    } catch {
      /* the button is still there */
    }
  };

  /** Signed out and the visitor tapped the orb or a role: sign in, then the call starts by itself. */
  const nudgeSignIn = () => {
    pendingStart = true;
    void unlockAudio(); // this tap is the user gesture the greeting needs later
    say('Continue with Google and Ava answers straight away.');
    signin.dataset.nudge = 'false';
    void signin.offsetWidth; // restart the animation
    signin.dataset.nudge = 'true';
    signin.scrollIntoView({ block: 'nearest', behavior: reduced ? 'auto' : 'smooth' });
    if (signInReady) promptSignIn();
    else void ensureSignIn();
  };

  // After the page has loaded and the browser is idle, and only once the panel is near the viewport
  // (a visit that starts lower down, e.g. at #pricing, loads it on the way back up).
  const whenIdle = (fn: () => void) => {
    // Safari has no requestIdleCallback.
    if (typeof window.requestIdleCallback === 'function') window.requestIdleCallback(fn, { timeout: 3000 });
    else setTimeout(fn, 1200);
  };
  const afterLoad = (fn: () => void) => {
    if (document.readyState === 'complete') whenIdle(fn);
    else window.addEventListener('load', () => whenIdle(fn), { once: true });
  };
  const near = new IntersectionObserver(
    (entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        near.disconnect();
        afterLoad(() => void ensureSignIn());
      }
    },
    { rootMargin: '600px 0px' },
  );
  near.observe(root);

  // ── Transcript ────────────────────────────────────────────────────────
  const addLine = (who: 'agent' | 'visitor') => {
    const li = document.createElement('li');
    li.className = 'live-line';
    li.dataset.who = who;
    const name = document.createElement('span');
    name.className = 'live-who';
    name.textContent = who === 'agent' ? 'Ava' : firstName || 'You';
    const text = document.createElement('span');
    text.className = 'live-text';
    li.append(name, text);
    log.append(li);
    log.hidden = false;
    return li;
  };
  const setLine = (li: HTMLLIElement, text: string) => {
    li.querySelector('.live-text')!.textContent = text;
    log.scrollTop = log.scrollHeight;
  };

  // ── What Ava is doing ─────────────────────────────────────────────────
  const resetSteps = () => {
    steps.clear();
    const li = document.createElement('li');
    li.className = 'live-act';
    li.dataset.status = 'idle';
    const icon = document.createElement('span');
    icon.className = 'live-act-icon';
    icon.setAttribute('aria-hidden', 'true');
    const text = document.createElement('span');
    text.textContent = 'Listening for what you need…';
    li.append(icon, text);
    acts.replaceChildren(li);
  };
  const onActivity = (ev: Activity) => {
    if (!ev?.id || !ev.label) return;
    acts.querySelector('[data-status="idle"]')?.remove();
    let li = steps.get(ev.id);
    if (!li) {
      li = document.createElement('li');
      li.className = 'live-act';
      const icon = document.createElement('span');
      icon.className = 'live-act-icon';
      icon.setAttribute('aria-hidden', 'true');
      li.append(icon, document.createElement('span'));
      acts.append(li);
      steps.set(ev.id, li);
    }
    li.dataset.status = ev.status || 'running';
    const body = li.lastElementChild!;
    body.textContent = ev.label;
    if (ev.detail) {
      const d = document.createElement('span');
      d.className = 'live-act-detail';
      d.textContent = ev.detail;
      body.append(d);
    }
    acts.scrollTop = acts.scrollHeight;
  };

  // ── Play the patient ──────────────────────────────────────────────────
  const pickRole = (btn: HTMLButtonElement | null) => {
    roles.forEach((b) => b.setAttribute('aria-pressed', String(b === btn)));
    const line = btn?.querySelector(`.live-role-say .r-${currentRegion()}`)?.textContent?.trim()
      ?? btn?.querySelector('.live-role-say')?.textContent?.trim() ?? '';
    cue.textContent = line.replace(/^“|”$/g, '');
    cue.hidden = !btn || !line;
  };
  roles.forEach((b) => b.setAttribute('aria-pressed', 'false'));

  /** A larger jitter buffer for Ava's audio (AGENT_AUDIO_BUFFER_MS): short pauses on the server are smoothed over. */
  const holdAudio = (track: RemoteTrack) => {
    const receiver = track.receiver as { jitterBufferTarget?: number | null; playoutDelayHint?: number } | undefined;
    if (!receiver) return;
    try {
      if (receiver.jitterBufferTarget !== undefined) receiver.jitterBufferTarget = AGENT_AUDIO_BUFFER_MS;
      else if (receiver.playoutDelayHint !== undefined) receiver.playoutDelayHint = AGENT_AUDIO_BUFFER_MS / 1000; // older Chrome
    } catch {
      /* not supported: plays as before */
    }
  };

  // ── Audio level → orb ─────────────────────────────────────────────────
  const analyser = (track: MediaStreamTrack): AnalyserNode | null => {
    if (!audioCtx) return null;
    try {
      const node = audioCtx.createAnalyser();
      node.fftSize = 512;
      audioCtx.createMediaStreamSource(new MediaStream([track])).connect(node);
      return node;
    } catch {
      return null;
    }
  };
  const buf = new Uint8Array(512);
  const level = (node: AnalyserNode | null) => {
    if (!node) return 0;
    node.getByteTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) {
      const v = (buf[i] - 128) / 128;
      sum += v * v;
    }
    return Math.min(1, Math.sqrt(sum / buf.length) * 4);
  };
  let smooth = 0;
  let shown = -1;
  const tick = () => {
    const voice = greetingPlaying ? greetingAnalyser : agentAnalyser;
    const target = state === 'speaking' ? level(voice) : state === 'listening' ? level(micAnalyser) * 0.8 : 0;
    smooth += (target - smooth) * 0.35;
    // On the orb only, and only when it visibly changes: a style write on the panel every frame repainted all of it.
    const rounded = Math.round(smooth * 100) / 100;
    if (rounded !== shown) {
      shown = rounded;
      orb.style.setProperty('--lvl', rounded.toFixed(2));
    }
    raf = requestAnimationFrame(tick);
  };

  // ── Countdown ─────────────────────────────────────────────────────────
  const startCountdown = (seconds: number) => {
    deadline = Date.now() + seconds * 1000;
    const step = () => {
      const left = Math.ceil((deadline - Date.now()) / 1000);
      timer.textContent = fmt(left);
      // The server ends the call at the cap; this is the browser's backstop.
      if (left < -5) void room?.disconnect();
    };
    step();
    countdown = window.setInterval(step, 250);
  };

  // ── The opening ───────────────────────────────────────────────────────
  /** Play the pre-rendered greeting now (inside the tap's audio unlock). False if it can't be played. */
  const playGreeting = (): boolean => {
    if (!audioCtx || audioCtx.state !== 'running' || !greeting) return false;
    try {
      const src = audioCtx.createBufferSource();
      src.buffer = greeting.buffer;
      src.connect(audioCtx.destination);
      greetingAnalyser = audioCtx.createAnalyser();
      greetingAnalyser.fftSize = 512;
      src.connect(greetingAnalyser);
      src.onended = () => greetingEnded(src);
      src.start();
      greetingSource = src;
      greetingPlaying = true;
    } catch {
      return false;
    }
    mark('greeting');
    setState('speaking');
    say('Ava is speaking.');
    panes.hidden = false;
    setLine(addLine('agent'), greeting.text);
    if (!reduced && !raf) raf = requestAnimationFrame(tick);
    return true;
  };

  const stopGreeting = () => {
    const src = greetingSource;
    greetingSource = null;
    greetingPlaying = false;
    try {
      src?.stop();
    } catch {
      /* already stopped */
    }
  };

  const greetingEnded = (src: AudioBufferSourceNode) => {
    if (src !== greetingSource) return; // stopped by cleanup
    greetingSource = null;
    greetingPlaying = false;
    mark('greeting done');
    if (!room) return;                  // still connecting: the mic is published once connected
    void publishMic();
    listenOrWait();
  };

  /** After the opening: the visitor's turn if Ava is there, else "Connecting…" until she joins. */
  const listenOrWait = () => {
    if (!IN_CALL.includes(state) || state === 'ending') return;
    if (agentJoined) {
      setState('listening');
      say(soundBlocked ? 'Your browser blocked the sound. Tap the button to hear Ava.' : 'Go ahead, Ava is listening.');
    } else {
      setState('connecting');
      say('Connecting you to Ava…');
    }
  };

  const publishMic = async () => {
    if (!room || !mic || micPublished || !lk) return;
    micPublished = true;
    try {
      await room.localParticipant.publishTrack(mic, { source: lk.Track.Source.Microphone });
      const micMst = room.localParticipant.getTrackPublication(lk.Track.Source.Microphone)?.track?.mediaStreamTrack;
      if (micMst) micAnalyser = analyser(micMst);
      mark('mic on');
    } catch {
      showError("Your microphone couldn't be connected. End the call and try again.");
    }
  };

  // ── Call ──────────────────────────────────────────────────────────────
  const cleanup = () => {
    cancelAnimationFrame(raf);
    raf = 0;
    window.clearInterval(countdown);
    window.clearTimeout(joinTimer);
    stopGreeting();
    soundBlocked = false;
    agentJoined = false;
    micPublished = false;
    shown = -1;
    orb.style.setProperty('--lvl', '0');
    audioBox.replaceChildren();
    agentAnalyser = micAnalyser = greetingAnalyser = null;
    segments.clear();
    void listener?.stop(); // a call the agent ended: the room is gone, so the last 15-s summary is what counts
    listener = null;
    stopTrack(mic);
    mic = null;
    room = null;
    t0 = 0;
  };

  const ended = () => {
    if (state === 'ended') return;
    cleanup();
    timer.textContent = fmt(maxSeconds);
    setState('ended');
    say('Call ended. Tap the button to talk again.');
    if (credential) void warmUp(); // a fresh connection for "Talk again"
  };

  const fail = (text: string) => {
    cleanup();
    setState(credential ? 'ready' : 'signed-out');
    showError(text);
    say('');
  };

  const start = async () => {
    if (!credential || Date.now() - credentialAt > CREDENTIAL_MAX_AGE_MS) {
      // Signed out, or the sign-in is older than Google allows: sign in again (automatic for a returning
      // visitor), then the call starts by itself.
      credential = '';
      pendingStart = true;
      void unlockAudio();
      setState('signed-out');
      say('Continue with Google and Ava answers straight away.');
      if (signInReady) promptSignIn();
      else void ensureSignIn();
      return;
    }
    t0 = performance.now();
    showError('');
    setState('connecting');
    say('Connecting you to the practice…');
    log.replaceChildren();
    resetSteps();
    saved.textContent = '';
    // Inside the tap: unlock audio before any await, or Safari keeps it muted.
    const unlocked = unlockAudio();

    // A microphone the browser hasn't been allowed yet is asked for first: if it's refused, no demo is spent
    // (and Ava isn't sent into an empty room). Already allowed, it opens alongside everything else.
    let micReady: Promise<LocalAudioTrack | MediaStreamTrack>;
    if (await micAllowed()) {
      micReady = acquireMic();
      micReady.catch(() => undefined); // handled below
    } else {
      say('Allow the microphone, and Ava answers straight away.');
      try {
        mic = await acquireMic();
      } catch (e) {
        return fail(micMessage(e));
      }
      micReady = Promise.resolve(mic);
      mark('mic allowed');
    }

    // Signed in a moment ago: the greeting may still be loading.
    if (warming) await Promise.race([warming, sleep(WARM_UP_WAIT_MS)]);
    await unlocked.catch(() => undefined);
    const greeted = playGreeting() ? greeting!.key : '';
    if (!greeted) say('Connecting you to the practice…');

    let res: Response;
    try {
      res = await fetch(`${api}/public/web-demo/start`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ credential, region: currentRegion(), greeted, ...attribution() }),
      });
    } catch {
      return fail("Can't reach the demo right now. Please try again in a minute.");
    }
    const body = (await res.json().catch(() => ({}))) as Partial<StartResponse> & { detail?: string };
    mark('token');
    if (res.status === 401) {
      cleanup();
      credential = '';
      setState('signed-out');
      showError(body.detail || 'Please sign in with Google again.');
      return;
    }
    if (!res.ok || !body.token || !body.url) return fail(body.detail || "The demo isn't available right now. Try the sample calls below.");
    maxSeconds = body.max_seconds ?? maxSeconds;

    try {
      mic = await micReady;
    } catch (e) {
      return fail(micMessage(e));
    }

    try {
      lk ??= await import('livekit-client');
      const { Room: LkRoom, RoomEvent, Track, ParticipantKind } = lk;
      const r = preparedRoom ?? new LkRoom({ audioCaptureDefaults: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      preparedRoom = null;
      room = r;

      r.on(RoomEvent.TrackSubscribed, (track: RemoteTrack, publication) => {
        if (track.kind !== Track.Kind.Audio) return;
        audioBox.append(track.attach());
        holdAudio(track);
        // The meter follows the agent's voice, not its background-sound track.
        if (!agentAnalyser || publication.trackName === AGENT_VOICE_TRACK) agentAnalyser = analyser(track.mediaStreamTrack);
        if (publication.trackName === AGENT_VOICE_TRACK && !listener) {
          listener = new ListenerStats(r, track);
          listener.start();
        }
      });
      // Autoplay rules can block the agent's audio even after the tap (Safari, iOS, muted sites).
      r.on(RoomEvent.AudioPlaybackStatusChanged, () => {
        if (room !== r) return;
        soundBlocked = !r.canPlaybackAudio;
        setState(state);
        if (soundBlocked) say('Your browser blocked the sound. Tap the button to hear Ava.');
      });
      r.on(RoomEvent.ParticipantConnected, (participant) => {
        if (participant.kind !== ParticipantKind.AGENT || agentJoined) return;
        agentJoined = true;
        mark('Ava joined');
        if (!greetingPlaying && state === 'connecting') listenOrWait();
      });
      r.on(RoomEvent.ParticipantAttributesChanged, (_changed, participant) => {
        if (participant === r.localParticipant) return;
        const next = AGENT_STATES[participant.attributes['lk.agent.state'] ?? ''];
        // While the browser plays the opening, the orb stays on it.
        if (next && !greetingPlaying && IN_CALL.includes(state) && state !== 'ending') {
          setState(next);
          say(next === 'speaking' ? 'Ava is speaking. Interrupt any time.' : next === 'thinking' ? 'Ava is thinking…' : 'Go ahead, Ava is listening.');
        }
      });
      r.on(RoomEvent.Disconnected, () => ended());
      r.registerTextStreamHandler('laudline.activity', async (reader) => {
        try {
          onActivity(JSON.parse(await reader.readAll()) as Activity);
        } catch {
          /* a malformed event is skipped, never fatal */
        }
      });
      r.registerTextStreamHandler('lk.transcription', async (reader, participant) => {
        const attrs = reader.info.attributes ?? {};
        const micSid = r.localParticipant.getTrackPublication(Track.Source.Microphone)?.trackSid;
        const visitor = participant.identity === r.localParticipant.identity
          || (!!micSid && attrs['lk.transcribed_track_id'] === micSid);
        const id = attrs['lk.segment_id'] || reader.info.id;
        const li = segments.get(id) ?? addLine(visitor ? 'visitor' : 'agent');
        segments.set(id, li);
        // Agent speech arrives word by word in one stream; the visitor's arrives as successive
        // streams that each carry the whole sentence so far. Either way: this stream's text wins.
        let text = '';
        for await (const chunk of reader) {
          text += chunk;
          setLine(li, text);
        }
      });

      await r.connect(body.url, body.token);
      mark('connected');
      // Ava is usually in the room already: /start sent her in before the browser connected.
      if ([...r.remoteParticipants.values()].some((p) => p.kind === ParticipantKind.AGENT)) {
        agentJoined = true;
        mark('Ava there');
      }
      if (!greetingPlaying) await publishMic(); // with an opening playing, the mic goes on when it ends
      try {
        await r.startAudio();
      } catch {
        // Not fatal: the orb asks for a tap (AudioPlaybackStatusChanged) and that tap retries.
      }
      soundBlocked = !r.canPlaybackAudio;
      panes.hidden = false;
      if (!greetingPlaying) {
        if (greeted) listenOrWait(); // the opening finished while connecting
        else {
          // The agent may already be speaking its greeting; don't overwrite that.
          if (state === 'connecting') setState(agentJoined ? 'listening' : 'connecting');
          else setState(state);
          say(soundBlocked
            ? 'Your browser blocked the sound. Tap the button to hear Ava.'
            : `Connected to ${body.practice_name ?? 'the practice'}. Ava will answer in a moment.`);
        }
      }
      startCountdown(maxSeconds);
      // A worker that is down or busy would otherwise leave the visitor in silence for the whole call.
      joinTimer = window.setTimeout(() => {
        if (room !== r) return;
        const agentHere = [...r.remoteParticipants.values()].some((p) => p.kind === ParticipantKind.AGENT);
        if (agentHere) return;
        void r.disconnect();
        showError("The receptionist didn't pick up. Please try again in a minute, or play the sample calls below.");
      }, AGENT_JOIN_TIMEOUT_MS);
      if (!reduced && !raf) raf = requestAnimationFrame(tick);
    } catch {
      const r = room;
      room = null;   // so its Disconnected event doesn't show "Call ended" over the error
      r?.removeAllListeners();
      void r?.disconnect();
      fail("Couldn't start the call. Please try again, or play the sample calls below.");
    }
  };

  const stop = () => {
    if (!room) {
      stopGreeting();
      return ended();
    }
    setState('ending');
    say('Ending the call…');
    stopGreeting();
    // The last summary of what the visitor heard goes out first, but never holds up the hang-up for long.
    const r = room;
    const sent = listener?.stop() ?? Promise.resolve();
    listener = null;
    void Promise.race([sent, new Promise((done) => window.setTimeout(done, 600))]).finally(() => void r.disconnect());
  };

  const unblockSound = () => {
    if (!room) return;
    void room.startAudio().then(() => {
      soundBlocked = !room?.canPlaybackAudio;
      setState(state);
      if (!soundBlocked) say('Sound on. Go ahead and talk to Ava.');
    }).catch(() => undefined);
  };

  orb.addEventListener('click', () => {
    if (state === 'signed-out') return nudgeSignIn();
    if (soundBlocked && room) return unblockSound();
    if (state === 'ready' || state === 'ended') void start();
    else if (state === 'listening' || state === 'thinking' || state === 'speaking') stop();
  });
  endBtn.addEventListener('click', stop);
  roles.forEach((b) =>
    b.addEventListener('click', () => {
      pickRole(b);
      if (state === 'signed-out') nudgeSignIn();
      else if (state === 'ready' || state === 'ended') void start();
    }),
  );
  document.addEventListener('regionchange', () => {
    pickRole(roles.find((b) => b.getAttribute('aria-pressed') === 'true') ?? null);
    if (credential) void loadGreeting(); // the other region's practice has its own greeting
  });
  again.addEventListener('click', () => void start());
  window.addEventListener('pagehide', () => void room?.disconnect());

  practiceForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = (new FormData(practiceForm).get('practice') ?? '').toString().trim();
    if (!name || !credential) return;
    saved.textContent = 'Saving…';
    try {
      const res = await fetch(`${api}/public/web-demo/lead`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ credential, practice_name: name }),
      });
      saved.textContent = res.ok ? 'Saved. Thanks!' : 'Couldn’t save that. Your sign-in may have expired.';
    } catch {
      saved.textContent = 'Couldn’t save that right now.';
    }
  });

  timer.textContent = fmt(maxSeconds);
  setState('signed-out');
}
