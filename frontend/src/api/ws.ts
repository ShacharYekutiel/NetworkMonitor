import type { WsMessage } from './types';

export type WsState = 'connecting' | 'open' | 'closed';
type Listener = (msg: WsMessage) => void;
type StateListener = (state: WsState) => void;

/** Reconnect backoff per api.md: 1 s, 2 s, 5 s, then 10 s max. */
export const BACKOFF_MS = [1000, 2000, 5000, 10000];

export function backoffDelay(attempt: number): number {
  return BACKOFF_MS[Math.min(attempt, BACKOFF_MS.length - 1)];
}

export function wsUrl(loc: Location = window.location): string {
  const proto = loc.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${loc.host}/ws`;
}

/** [dash-D1] Sensor / device ids a dashboard view renders (api.md § [dash-D1] WebSocket). */
export type ValueInterest = { sensors: readonly number[]; devices: readonly number[] };

/** [dash-D1] Id topics of at most `max` ids each (`sensors:1,2,3`). */
export function idTopics(
  family: 'sensors' | 'devices',
  ids: Iterable<number>,
  max = 1000,
): string[] {
  const all = [...ids].sort((a, b) => a - b);
  const out: string[] = [];
  for (let i = 0; i < all.length; i += max)
    out.push(`${family}:${all.slice(i, i + max).join(',')}`);
  return out;
}

export type LiveSocketOptions = {
  onUnauthorized?: () => void;
  onSetupRequired?: () => void;
  /** Called when a connection opens after a previous one dropped. */
  onReconnect?: () => void;
  /**
   * [ws-burst] The server dropped frames for this socket (`resync`): everything shown must be
   * refetched. An older server never sends it.
   */
  onResync?: () => void;
  socketFactory?: (url: string) => WebSocket;
};

/** The single shared WebSocket connection with auto-reconnect. */
export class LiveSocket {
  private ws: WebSocket | null = null;
  private listeners = new Set<Listener>();
  private stateListeners = new Set<StateListener>();
  private attempt = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private stopped = true;
  private hadOpen = false;
  private _state: WsState = 'closed';
  /** [2b-3] live topics (syslog, trap) with reference counts */
  private topics = new Map<string, number>();
  /**
   * [dash-D1] Value interest (architecture § IT.2.4). Any "all values" claim keeps the socket
   * unfiltered (today's behaviour); the socket is `filtered` only while no claim is held and at
   * least one declaration exists, and then carries the union of the declared ids.
   */
  private allClaims = 0;
  private declarations = new Map<number, ValueInterest>();
  private nextDecl = 1;
  /** the server answered `overflow: true`: unfiltered until the declarations change */
  private overflow = false;
  /** what this connection has told the server */
  private sentFiltered = false;
  private sentSensors = new Set<number>();
  private sentDevices = new Set<number>();

  constructor(private readonly opts: LiveSocketOptions = {}) {}

  get state(): WsState {
    return this._state;
  }

  private setState(s: WsState) {
    this._state = s;
    this.stateListeners.forEach((l) => l(s));
  }

  subscribe(l: Listener): () => void {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  }

  onState(l: StateListener): () => void {
    this.stateListeners.add(l);
    return () => this.stateListeners.delete(l);
  }

  /**
   * [2b-3] Subscribes to a server topic (e.g. "syslog"). Reference-counted: the server is told
   * on the first subscriber and when the last one leaves; topics are re-sent after a reconnect.
   */
  subscribeTopic(topic: string): () => void {
    const n = this.topics.get(topic) ?? 0;
    this.topics.set(topic, n + 1);
    if (n === 0) this.send({ type: 'subscribe', topics: [topic] });
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const c = (this.topics.get(topic) ?? 1) - 1;
      if (c <= 0) {
        this.topics.delete(topic);
        this.send({ type: 'unsubscribe', topics: [topic] });
      } else this.topics.set(topic, c);
    };
  }

  /**
   * [dash-D1] A consumer that renders sensor values it did not declare (the tree, sensor lists,
   * today's home page…) holds this while mounted: the socket stays unfiltered.
   */
  claimAllValues(): () => void {
    this.allClaims += 1;
    this.syncInterest();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.allClaims -= 1;
      this.syncInterest();
    };
  }

  /** [dash-D1] A dashboard view declares the ids of its `subscribe` lists while mounted. */
  declareValues(interest: ValueInterest): () => void {
    const id = this.nextDecl++;
    this.declarations.set(id, {
      sensors: [...interest.sensors],
      devices: [...interest.devices],
    });
    this.overflow = false;
    this.syncInterest();
    return () => {
      if (!this.declarations.delete(id)) return;
      this.overflow = false;
      this.syncInterest();
    };
  }

  /** [dash-D1] Whether the socket is (to be) filtered, and the ids it carries. */
  valueInterest(): { filtered: boolean; sensors: number[]; devices: number[] } {
    const filtered = this.allClaims === 0 && this.declarations.size > 0 && !this.overflow;
    const sensors = new Set<number>();
    const devices = new Set<number>();
    if (filtered)
      for (const d of this.declarations.values()) {
        d.sensors.forEach((x) => sensors.add(x));
        d.devices.forEach((x) => devices.add(x));
      }
    return {
      filtered,
      sensors: [...sensors].sort((a, b) => a - b),
      devices: [...devices].sort((a, b) => a - b),
    };
  }

  /** [dash-D1] Sends only the difference between what the server has and what is wanted. */
  private syncInterest(): void {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    const want = this.valueInterest();
    if (!want.filtered) {
      if (this.sentFiltered) {
        // unsubscribing `filtered` also clears the socket's id sets on the server
        this.send({ type: 'unsubscribe', topics: ['filtered'] });
        this.sentFiltered = false;
        this.sentSensors.clear();
        this.sentDevices.clear();
      }
      return;
    }
    const wantS = new Set(want.sensors);
    const wantD = new Set(want.devices);
    const addS = want.sensors.filter((x) => !this.sentSensors.has(x));
    const addD = want.devices.filter((x) => !this.sentDevices.has(x));
    const remS = [...this.sentSensors].filter((x) => !wantS.has(x));
    const remD = [...this.sentDevices].filter((x) => !wantD.has(x));
    // ids first, then `filtered`: no value frame of a declared sensor is ever skipped
    const add = [...idTopics('sensors', addS), ...idTopics('devices', addD)];
    if (add.length) this.send({ type: 'subscribe', topics: add });
    const rem = [...idTopics('sensors', remS), ...idTopics('devices', remD)];
    if (rem.length) this.send({ type: 'unsubscribe', topics: rem });
    this.sentSensors = wantS;
    this.sentDevices = wantD;
    if (!this.sentFiltered) {
      this.send({ type: 'subscribe', topics: ['filtered'] });
      this.sentFiltered = true;
    }
  }

  /** Currently subscribed topics (sorted). */
  activeTopics(): string[] {
    return [...this.topics.keys()].sort();
  }

  private send(msg: unknown): void {
    const ws = this.ws;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(msg));
  }

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.connect();
  }

  stop(): void {
    this.stopped = true;
    this.hadOpen = false;
    this.attempt = 0;
    if (this.timer) clearTimeout(this.timer);
    if (this.pingTimer) clearInterval(this.pingTimer);
    this.timer = null;
    this.pingTimer = null;
    const ws = this.ws;
    this.ws = null;
    if (ws) {
      ws.onclose = null;
      ws.close(1000);
    }
    this.setState('closed');
  }

  private connect() {
    if (this.stopped) return;
    this.setState('connecting');
    let ws: WebSocket;
    try {
      ws = this.opts.socketFactory ? this.opts.socketFactory(wsUrl()) : new WebSocket(wsUrl());
    } catch {
      this.scheduleReconnect();
      return;
    }
    this.ws = ws;
    ws.onopen = () => {
      this.attempt = 0;
      this.setState('open');
      if (this.hadOpen) this.opts.onReconnect?.();
      this.hadOpen = true;
      if (this.topics.size)
        ws.send(JSON.stringify({ type: 'subscribe', topics: this.activeTopics() }));
      // [dash-D1] a new connection starts unfiltered: send the value interest again
      this.sentFiltered = false;
      this.sentSensors.clear();
      this.sentDevices.clear();
      this.overflow = false;
      this.syncInterest();
      if (this.pingTimer) clearInterval(this.pingTimer);
      this.pingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'ping' }));
      }, 25000);
    };
    ws.onmessage = (ev: MessageEvent) => {
      let msg: WsMessage;
      try {
        msg = JSON.parse(String(ev.data)) as WsMessage;
      } catch {
        return;
      }
      if (!msg || typeof msg.type !== 'string') return;
      if (msg.type === 'resync') this.opts.onResync?.();
      // [dash-D1] over the id limit the server falls back to unfiltered: stay so until the
      // declarations change
      if (msg.type === 'subscribed' && (msg.data as { overflow?: unknown })?.overflow === true) {
        this.overflow = true;
        this.sentFiltered = false;
        this.sentSensors.clear();
        this.sentDevices.clear();
      }
      this.listeners.forEach((l) => l(msg));
    };
    ws.onclose = (ev: CloseEvent) => {
      if (this.pingTimer) clearInterval(this.pingTimer);
      this.pingTimer = null;
      this.ws = null;
      if (ev.code === 4401) {
        this.stopped = true;
        this.setState('closed');
        this.opts.onUnauthorized?.();
        return;
      }
      if (ev.code === 4403) {
        this.stopped = true;
        this.setState('closed');
        this.opts.onSetupRequired?.();
        return;
      }
      this.setState('closed');
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect() {
    if (this.stopped) return;
    const delay = backoffDelay(this.attempt);
    this.attempt += 1;
    this.timer = setTimeout(() => this.connect(), delay);
  }
}
