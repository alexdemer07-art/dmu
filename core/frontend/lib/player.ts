import {
  api,
  card,
  identify,
  key,
  message,
  read,
  save,
  stream,
  wavePath,
  type Track,
  type Wave,
} from "./api";
import { copy } from "./offline";

export type Queue = { items: Track[]; index: number; wave?: Wave };
export function editQueue(q: Queue, from: number, to: number | null): Queue {
  if (from === q.index && to === null) return q;
  const entries = q.items.map((track, i) => ({ track, i }));
  const [moved] = entries.splice(from, 1);
  if (to !== null) entries.splice(to, 0, moved);
  return {
    ...q,
    items: entries.map((e) => e.track),
    index: entries.findIndex((e) => e.i === q.index),
  };
}
export function shuffled(q: Queue) {
  const items = q.items.slice();
  for (let i = items.length - 1; i > q.index + 1; i--) {
    const j = q.index + 1 + Math.floor(Math.random() * (i - q.index));
    [items[i], items[j]] = [items[j], items[i]];
  }
  return { ...q, items };
}

export class ListeningTime {
  private previous = 0;
  private wall = 0;
  private pending = 0;
  private total = 0;
  private qualified = false;
  start(pos: number, now = Date.now()) {
    this.previous = pos;
    this.wall = now;
  }
  tick(pos: number, now = Date.now()) {
    const delta = Math.max(
      0,
      Math.min(pos - this.previous, (now - this.wall) / 1000),
    );
    this.start(pos, now);
    this.pending += delta;
    this.total += delta;
  }
  packet(force = false, completed = false) {
    if (this.pending < (force ? 5 : 30)) return;
    const qualified = !this.qualified && this.total >= 30;
    this.qualified ||= qualified;
    const seconds = Math.min(3600, Math.floor(this.pending));
    this.pending -= seconds;
    return { seconds, qualified, completed };
  }
}

type Snapshot = Queue & {
  dj: boolean;
  repeat: number;
  playing: boolean;
  loading: boolean;
  preview: boolean;
  timer: number;
  speed: number;
};
export class Player {
  private state: Snapshot;
  private rates = { music: 1, podcast: 1 };
  private updates = new Set<() => void>();
  private version = 0;
  private audio?: HTMLAudioElement;
  private localUrl = "";
  private nextFill?: Promise<void>;
  private fillingWave?: Wave;
  private prepared = false;
  private stopTimer?: ReturnType<typeof setTimeout>;
  private meter = new ListeningTime();
  private canonical = "";
  private lastProgress = 0;
  private cursor = 0;
  private id: string;
  private bands?: BiquadFilterNode[];
  private context?: AudioContext;
  private alternate?: HTMLAudioElement;
  private gains = new Map<HTMLAudioElement, GainNode>();
  private transition?: ReturnType<typeof setTimeout>;
  private mixing = false;
  private failedMix = false;
  get output() {
    return this.audio;
  }
  readonly subscribe = (cb: () => void) => {
    this.updates.add(cb);
    return () => {
      this.updates.delete(cb);
    };
  };
  readonly snapshot = () => this.state;
  get current() {
    return this.state.items[this.state.index];
  }
  get position() {
    return this.prepared ? this.audio?.currentTime || 0 : this.cursor;
  }
  get duration() {
    return (
      (this.prepared && Number.isFinite(this.audio?.duration)
        ? this.audio?.duration
        : this.current?.duration) || 0
    );
  }
  constructor(
    readonly user: string,
    private notify: (s: string) => void,
  ) {
    this.id = "dmu:queue:v1:" + user;
    const saved = read<Queue & { cursor: number; repeat: number }>(this.id, {
      items: [],
      index: -1,
      cursor: 0,
      repeat: 0,
    });
    this.cursor = saved.cursor;
    this.state = {
      ...saved,
      dj: false,
      playing: false,
      loading: false,
      preview: false,
      timer: 0,
      speed: 1,
    };
  }
  private update(p: Partial<Snapshot>) {
    this.state = { ...this.state, ...p };
    this.updates.forEach((cb) => cb());
  }
  private remember() {
    const { items, index, wave, repeat } = this.state;
    save(this.id, { items, index, wave, repeat, cursor: this.position });
  }
  private report(force = false, completed = false) {
    const t = this.current;
    if (!t || !this.prepared || this.state.preview) return;
    if (t.show_id) {
      if (!force && Date.now() - this.lastProgress < 15000) return;
      this.lastProgress = Date.now();
      api("podcasts/progress", {
        episode_id: t.id,
        position_ms: Math.round(this.position * 1000),
        duration_ms: Math.round(this.duration * 1000),
      }).catch(() => {});
    } else if (this.canonical) {
      const packet = this.meter.packet(force, completed);
      if (packet)
        api("listens", { ...packet, track_id: this.canonical }).catch(() => {});
    }
  }
  private media() {
    if (!("mediaSession" in navigator) || !this.current) return;
    const t = this.current;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: t.title,
        artist: t.artist || "",
        album: t.album || "",
        artwork: [{ src: t.cover || "/icons/icon-512.png" }],
      });
    } catch {}
  }
  connect(audio: HTMLAudioElement) {
    this.audio = audio;
    const ctrl = new AbortController();
    this.alternate = new Audio();
    for (const audio of [this.audio, this.alternate]) {
      const on = (event: string, f: () => void) =>
        audio.addEventListener(
          event,
          () => {
            if (audio === this.audio) f();
          },
          { signal: ctrl.signal },
        );
      on("playing", () => {
        if (this.prepared) {
          this.meter.start(audio.currentTime);
          this.update({ playing: true, loading: false });
        }
      });
      on("waiting", () => {
        if (this.prepared && !audio.paused) this.update({ loading: true });
      });
      on("pause", () => {
        if (this.prepared && audio.paused) {
          this.stopMix();
          this.report(true, audio.ended);
          this.remember();
          this.update({ playing: false, loading: false });
        }
      });
      on("timeupdate", () => {
        if (!this.prepared || audio.paused) return;
        this.meter.tick(this.position);
        this.report();
        if (this.state.timer && Date.now() >= this.state.timer) {
          this.pause();
          this.timer(0);
          return;
        }
        this.tryMix();
        if ("mediaSession" in navigator && this.duration > 0) {
          try {
            navigator.mediaSession.setPositionState({
              duration: this.duration,
              position: Math.min(this.position, this.duration),
              playbackRate: audio.playbackRate,
            });
          } catch {}
        }
      });
      on("ended", () => {
        if (this.prepared && audio.ended) {
          this.report(true, true);
          this.next(true);
        }
      });
      on("error", () => {
        if (this.prepared && audio.error) this.fallback();
      });
    }
    const persist = () => {
      this.report(true);
      this.remember();
    };
    window.addEventListener("pagehide", persist, { signal: ctrl.signal });
    document.addEventListener(
      "visibilitychange",
      () => {
        if (document.hidden) persist();
      },
      { signal: ctrl.signal },
    );
    const interval = setInterval(() => {
      if (this.state.playing) this.remember();
    }, 10000);
    const actions: Partial<
      Record<MediaSessionAction, MediaSessionActionHandler>
    > = {
      play: () => this.resume(),
      pause: () => this.pause(),
      nexttrack: () => this.next(),
      previoustrack: () => this.previous(),
      seekto: (e) => this.seek(e.seekTime ?? 0),
      seekbackward: (e) => this.seek(this.position - (e.seekOffset || 15)),
      seekforward: (e) => this.seek(this.position + (e.seekOffset || 15)),
    };
    const handlers = (active: boolean) => {
      if (!("mediaSession" in navigator)) return;
      for (const [name, fn] of Object.entries(actions)) {
        try {
          navigator.mediaSession.setActionHandler(
            name as MediaSessionAction,
            active ? fn : null,
          );
        } catch {}
      }
    };
    handlers(true);
    return () => {
      persist();
      ctrl.abort();
      handlers(false);
      clearInterval(interval);
      clearTimeout(this.stopTimer);
      if ("mediaSession" in navigator) navigator.mediaSession.metadata = null;
      this.reset();
      this.context?.close();
      this.context = undefined;
      this.bands = undefined;
      this.gains.clear();
    };
  }
  private stopMix() {
    if (!this.mixing) return;
    this.mixing = false;
    clearTimeout(this.transition);
    const other = this.alternate!;
    other.pause();
    other.removeAttribute("src");
    other.load();
    for (const gain of this.gains.values()) {
      gain.gain.cancelScheduledValues(0);
      gain.gain.value = 1;
    }
  }
  // Start the following track silently. Only transfer control once it really plays.
  private async tryMix() {
    const { items, index, dj, wave, preview, repeat } = this.state;
    const t = items[index + 1];
    const remaining = this.duration - this.position;
    if (
      !dj ||
      !wave ||
      this.mixing ||
      this.failedMix ||
      preview ||
      repeat === 2 ||
      this.current.show_id ||
      !t ||
      t.show_id ||
      remaining > 8 ||
      remaining < 0.5 ||
      this.duration < 16 ||
      !navigator.onLine
    )
      return;
    this.mixing = true;
    const token = this.version;
    const next = this.alternate!;
    const old = this.audio!;
    const valid = () =>
      this.mixing &&
      token === this.version &&
      this.state.items[this.state.index + 1] === t;
    try {
      const id = await identify(t);
      if (!valid()) return;
      const gainIn = this.gains.get(next)!.gain;
      const gainOut = this.gains.get(old)!.gain;
      gainIn.value = 0;
      next.src = stream(id);
      next.playbackRate = this.state.speed;
      await next.play();
      if (!valid()) return;
      const now = this.context!.currentTime;
      const duration = Math.min(
        8,
        Math.max(0.1, (this.duration - this.position) / this.state.speed),
      );
      gainIn.setValueAtTime(0, now);
      gainIn.linearRampToValueAtTime(1, now + duration);
      gainOut.setValueAtTime(1, now);
      gainOut.linearRampToValueAtTime(0, now + duration);
      this.report(true, true);
      this.version++;
      this.audio = next;
      this.alternate = old;
      this.canonical = id;
      this.meter = new ListeningTime();
      this.meter.start(next.currentTime);
      this.update({ index: index + 1, loading: false, playing: true });
      this.media();
      this.remember();
      this.transition = setTimeout(() => this.stopMix(), duration * 1000);
      if (index + 1 >= items.length - 4) this.fill();
    } catch {
      if (valid()) {
        this.failedMix = true;
        this.stopMix();
      }
    }
  }
  private reset() {
    this.stopMix();
    this.failedMix = false;
    this.version++;
    this.prepared = false;
    this.audio?.pause();
    this.audio?.removeAttribute("src");
    this.audio?.load();
    if (this.localUrl) URL.revokeObjectURL(this.localUrl);
    this.localUrl = "";
    this.canonical = "";
  }
  private async run() {
    const token = this.version;
    try {
      await this.audio!.play();
    } catch (e) {
      if (
        this.version !== token ||
        this.audio?.error ||
        (e as Error).name === "AbortError"
      )
        return;
      this.update({ playing: false, loading: false });
      this.notify("Нажмите «Воспроизвести», чтобы продолжить");
    }
  }
  private fallback() {
    const t = this.current;
    if (!t) return;
    const numeric = /^\d+$/.test(key(t));
    if (numeric && !t.show_id && !this.state.preview && navigator.onLine) {
      this.notify("Доступно только превью");
      this.update({ preview: true });
      this.source("/api/preview?track_id=" + key(t), 0);
    } else {
      this.reset();
      this.update({ playing: false, loading: false });
      this.notify(
        navigator.onLine
          ? "Не удалось воспроизвести. Выберите другой трек."
          : "Нет сети. Откройте раздел «Загрузки».",
      );
    }
  }
  private source(url: string, start: number) {
    const a = this.audio!;
    this.prepared = true;
    a.src = url;
    a.playbackRate = this.state.speed;
    if (start > 0) a.currentTime = start;
    this.media();
    this.run();
  }
  async play(items: Track[], index = 0, wave?: Wave, start?: number) {
    const t = items[index];
    if (!t || !this.audio) return;
    this.report(true);
    this.reset();
    const token = this.version;
    this.meter = new ListeningTime();
    this.cursor = start ?? (t.played ? 0 : (t.position_ms || 0) / 1000);
    this.update({
      items,
      index,
      wave,
      speed: t.show_id ? this.rates.podcast : this.rates.music,
      playing: false,
      loading: true,
      preview: false,
    });
    this.remember();
    this.context?.resume().catch(() => {});
    try {
      if (t.show_id) {
        this.source(
          "/api/podcasts/episodes/" +
            encodeURIComponent(t.id) +
            "/stream?proxy=1",
          this.cursor,
        );
        return;
      }
      const local = await copy(this.user, t).catch(() => undefined);
      if (token !== this.version) return;
      const id = local ? "tr_" + key(t) : await identify(t);
      if (token !== this.version) return;
      this.canonical = id;
      this.source(
        local ? (this.localUrl = URL.createObjectURL(local)) : stream(id),
        this.cursor,
      );
      const tracks = items
        .slice(index + 1, index + 3)
        .filter((s) => !s.show_id)
        .map(card);
      if (tracks.length && navigator.onLine)
        api("warm", { tracks }).catch(() => {});
      if (wave && index >= items.length - 4) this.fill();
    } catch (e) {
      if (token === this.version) {
        this.update({ loading: false });
        this.notify(message(e));
      }
    }
  }
  private fill() {
    const { items, wave } = this.state;
    if (!wave) return;
    if (this.nextFill && this.fillingWave === wave) return this.nextFill;
    this.fillingWave = wave;
    this.nextFill = api<{ tracks: Track[] }>(wavePath(wave, items))
      .then(({ tracks }) => {
        if (this.state.wave !== wave) return;
        const seen = new Set(this.state.items.map(key));
        const more = tracks.filter((t) => wave.station || !seen.has(key(t)));
        this.update({ items: [...this.state.items, ...more] });
        this.remember();
      })
      .catch((e) => this.notify(message(e)))
      .finally(() => {
        if (this.fillingWave === wave) this.nextFill = undefined;
      });
    return this.nextFill;
  }
  async next(ended = false) {
    if (ended && this.state.repeat === 2) {
      this.seek(0);
      this.resume();
      return;
    }
    const token = this.version;
    if (this.state.index + 1 === this.state.items.length && this.state.wave)
      await this.fill();
    if (token !== this.version) return;
    const { items, index, wave, repeat } = this.state;
    if (index + 1 < items.length) this.play(items, index + 1, wave);
    else if (repeat === 1) this.play(items, 0, wave, 0);
    else {
      this.pause();
      if (ended) this.seek(0);
      else this.notify("Конец очереди");
    }
  }
  previous() {
    const { items, index, wave } = this.state;
    if (this.position > 4 || index === 0) this.seek(0);
    else this.play(items, index - 1, wave);
  }
  pause() {
    this.stopMix();
    if (!this.prepared) this.version++;
    this.audio?.pause();
    this.update({ playing: false, loading: false });
  }
  resume() {
    if (!this.current || this.state.loading) return;
    if (this.prepared) {
      this.context?.resume().catch(() => {});
      this.run();
    } else
      this.play(
        this.state.items,
        this.state.index,
        this.state.wave,
        this.cursor,
      );
  }
  toggle() {
    if (this.state.playing || this.state.loading) this.pause();
    else this.resume();
  }
  seek(seconds: number) {
    this.stopMix();
    this.cursor = Math.max(0, Math.min(this.duration, seconds));
    if (this.audio && this.prepared) this.audio.currentTime = this.cursor;
    this.meter.start(this.cursor);
    this.remember();
  }
  repeat() {
    this.stopMix();
    this.update({ repeat: (this.state.repeat + 1) % 3 });
    this.remember();
  }
  shuffle() {
    this.stopMix();
    this.update(shuffled(this.state));
    this.remember();
  }
  edit(from: number, to: number | null) {
    this.stopMix();
    this.update(editQueue(this.state, from, to));
    this.remember();
  }
  add(t: Track, next: boolean) {
    this.stopMix();
    if (!this.current) {
      this.play([t]);
      return;
    }
    const items = this.state.items.slice();
    items.splice(next ? this.state.index + 1 : items.length, 0, t);
    this.update({ items });
    this.remember();
    this.notify("Добавлено в очередь");
  }
  timer(min: number) {
    clearTimeout(this.stopTimer);
    this.update({ timer: min ? Date.now() + min * 60000 : 0 });
    if (min)
      this.stopTimer = setTimeout(() => {
        this.pause();
        this.timer(0);
      }, min * 60000);
  }
  rate(speed: number) {
    this.audio!.playbackRate = speed;
    this.rates[this.current.show_id ? "podcast" : "music"] = speed;
    this.update({ speed });
  }
  dj(enabled: boolean) {
    if (enabled) this.effects();
    else this.stopMix();
    this.update({ dj: enabled });
  }
  private effects() {
    if (!this.bands) {
      const ctx = (this.context = new AudioContext());
      const input = ctx.createGain();
      for (const a of [this.audio!, this.alternate!]) {
        const g = ctx.createGain();
        this.gains.set(a, g);
        ctx.createMediaElementSource(a).connect(g).connect(input);
      }
      this.bands = [80, 300, 1000, 4000, 12000].map((f) => {
        const b = ctx.createBiquadFilter();
        b.type = "peaking";
        b.frequency.value = f;
        return b;
      });
      this.bands
        .reduce<AudioNode>((a, b) => a.connect(b), input)
        .connect(ctx.destination);
    }
    this.context?.resume();
  }
  equalize(i: number, gain: number) {
    this.effects();
    this.bands![i].gain.value = gain;
  }
}
