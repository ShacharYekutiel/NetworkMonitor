import { describe, expect, it, vi } from 'vitest';
import { LiveSocket } from './ws';

class FakeWs {
  static OPEN = 1;
  readyState = 0;
  sent: string[] = [];
  onopen: (() => void) | null = null;
  onclose: ((e: { code: number }) => void) | null = null;
  onmessage: ((e: { data: string }) => void) | null = null;
  send(s: string) {
    this.sent.push(s);
  }
  close() {}
  open() {
    this.readyState = 1;
    this.onopen?.();
  }
}

describe('[2b-3] LiveSocket topics', () => {
  it('subscribes once per topic, unsubscribes after the last user and re-sends on open', () => {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket ??= FakeWs;
    const sockets: FakeWs[] = [];
    const s = new LiveSocket({
      socketFactory: () => {
        const w = new FakeWs();
        sockets.push(w);
        return w as unknown as WebSocket;
      },
    });
    const a = s.subscribeTopic('syslog'); // before connect: remembered only
    s.start();
    sockets[0].open();
    expect(sockets[0].sent.map((x) => JSON.parse(x))).toEqual([
      { type: 'subscribe', topics: ['syslog'] },
    ]);
    const b = s.subscribeTopic('syslog');
    const c = s.subscribeTopic('trap');
    expect(sockets[0].sent.length).toBe(2);
    a();
    a(); // idempotent
    expect(sockets[0].sent.length).toBe(2);
    b();
    expect(JSON.parse(sockets[0].sent[2])).toEqual({ type: 'unsubscribe', topics: ['syslog'] });
    expect(s.activeTopics()).toEqual(['trap']);
    c();
    expect(s.activeTopics()).toEqual([]);
    s.stop();
  });
});

describe('[ws-burst] resync', () => {
  function setup(opts: { onResync?: () => void; onReconnect?: () => void }) {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket ??= FakeWs;
    const sockets: FakeWs[] = [];
    const s = new LiveSocket({
      ...opts,
      socketFactory: () => {
        const w = new FakeWs();
        sockets.push(w);
        return w as unknown as WebSocket;
      },
    });
    return { s, sockets };
  }

  it('calls onResync for a resync frame and still delivers it to listeners', () => {
    let resyncs = 0;
    const { s, sockets } = setup({ onResync: () => (resyncs += 1) });
    const seen: string[] = [];
    s.subscribe((m) => seen.push(m.type));
    s.start();
    sockets[0].open();
    sockets[0].onmessage?.({ data: JSON.stringify({ type: 'event.created', ts: '', data: {} }) });
    sockets[0].onmessage?.({
      data: JSON.stringify({ type: 'resync', ts: '', data: { reason: 'overflow', dropped: 3 } }),
    });
    expect(resyncs).toBe(1);
    expect(seen).toEqual(['event.created', 'resync']);
    expect(s.state).toBe('open'); // the socket stays open
    s.stop();
  });

  it('works without onResync (and an older server never sends resync)', () => {
    let reconnects = 0;
    const { s, sockets } = setup({ onReconnect: () => (reconnects += 1) });
    s.start();
    sockets[0].open();
    expect(() =>
      sockets[0].onmessage?.({ data: JSON.stringify({ type: 'resync', ts: '', data: {} }) }),
    ).not.toThrow();
    expect(reconnects).toBe(0);
    s.stop();
  });
});

// [dash-D1] value-interest claims and declarations (architecture § IT.2.4)
describe('[dash-D1] LiveSocket value interest', () => {
  function make() {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket ??= FakeWs;
    const sockets: FakeWs[] = [];
    const s = new LiveSocket({
      socketFactory: () => {
        const w = new FakeWs();
        sockets.push(w);
        return w as unknown as WebSocket;
      },
    });
    s.start();
    sockets[0].open();
    const sent = (i = 0) => sockets[i].sent.map((x) => JSON.parse(x));
    return { s, sockets, sent };
  }

  it('nothing is sent while no dashboard declares (today: every socket unfiltered)', () => {
    const { s, sent } = make();
    const all = s.claimAllValues();
    all();
    expect(sent()).toEqual([]);
    expect(s.valueInterest()).toEqual({ filtered: false, sensors: [], devices: [] });
    s.stop();
  });

  it('a declaration alone: ids first, then `filtered`; diffs on change; release unfilters', () => {
    const { s, sent } = make();
    const a = s.declareValues({ sensors: [5, 3], devices: [9] });
    expect(sent()).toEqual([
      { type: 'subscribe', topics: ['sensors:3,5', 'devices:9'] },
      { type: 'subscribe', topics: ['filtered'] },
    ]);
    const b = s.declareValues({ sensors: [5, 7], devices: [] });
    expect(sent().slice(2)).toEqual([{ type: 'subscribe', topics: ['sensors:7'] }]);
    a();
    expect(sent().slice(3)).toEqual([{ type: 'unsubscribe', topics: ['sensors:3', 'devices:9'] }]);
    b();
    expect(sent().slice(4)).toEqual([{ type: 'unsubscribe', topics: ['filtered'] }]);
    b(); // idempotent
    expect(sent()).toHaveLength(5);
    s.stop();
  });

  it('an "all values" claim keeps or makes the socket unfiltered, in either order', () => {
    const { s, sent } = make();
    const all = s.claimAllValues();
    const d = s.declareValues({ sensors: [1], devices: [] });
    expect(sent()).toEqual([]); // claim first: never filtered
    all();
    expect(sent()).toEqual([
      { type: 'subscribe', topics: ['sensors:1'] },
      { type: 'subscribe', topics: ['filtered'] },
    ]);
    const all2 = s.claimAllValues(); // claim after: unfiltered again (and the ids cleared)
    expect(sent().slice(2)).toEqual([{ type: 'unsubscribe', topics: ['filtered'] }]);
    all2();
    expect(sent().slice(3)).toEqual([
      { type: 'subscribe', topics: ['sensors:1'] },
      { type: 'subscribe', topics: ['filtered'] },
    ]);
    d();
    s.stop();
  });

  it('declarations before the connection opens are sent on open; a reconnect re-sends', () => {
    (globalThis as unknown as { WebSocket: unknown }).WebSocket ??= FakeWs;
    const sockets: FakeWs[] = [];
    const s = new LiveSocket({
      socketFactory: () => {
        const w = new FakeWs();
        sockets.push(w);
        return w as unknown as WebSocket;
      },
    });
    const t = s.subscribeTopic('syslog');
    s.declareValues({ sensors: [2], devices: [4] });
    s.start();
    sockets[0].open();
    const first = sockets[0].sent.map((x) => JSON.parse(x));
    expect(first).toEqual([
      { type: 'subscribe', topics: ['syslog'] },
      { type: 'subscribe', topics: ['sensors:2', 'devices:4'] },
      { type: 'subscribe', topics: ['filtered'] },
    ]);
    // drop and reconnect: the new socket gets the same again
    vi.useFakeTimers();
    sockets[0].onclose?.({ code: 1006 });
    vi.advanceTimersByTime(1000);
    vi.useRealTimers();
    sockets[1].open();
    expect(sockets[1].sent.map((x) => JSON.parse(x))).toEqual(first);
    t();
    s.stop();
  });

  it('overflow: unfiltered until the declarations change', () => {
    const { s, sockets, sent } = make();
    const a = s.declareValues({ sensors: [1, 2], devices: [] });
    sockets[0].onmessage?.({
      data: JSON.stringify({
        type: 'subscribed',
        ts: '',
        data: {
          topics: ['filtered'],
          filtered: false,
          sensor_ids: 0,
          device_ids: 0,
          binding_ids: 0,
          overflow: true,
        },
      }),
    });
    expect(s.valueInterest().filtered).toBe(false);
    const n = sent().length;
    const b = s.declareValues({ sensors: [3], devices: [] });
    expect(sent().slice(n)).toEqual([
      { type: 'subscribe', topics: ['sensors:1,2,3'] },
      { type: 'subscribe', topics: ['filtered'] },
    ]);
    a();
    b();
    s.stop();
  });

  it('splits long id lists into topics of at most 1000 ids', () => {
    const { s, sent } = make();
    s.declareValues({ sensors: Array.from({ length: 2500 }, (_, i) => i + 1), devices: [] });
    const topics = sent()[0].topics as string[];
    expect(topics.map((x) => x.split(',').length)).toEqual([1000, 1000, 500]);
    expect(topics[1].startsWith('sensors:1001,')).toBe(true);
    s.stop();
  });

  it('other messages reach the listeners unchanged', () => {
    const { s, sockets } = make();
    const got: unknown[] = [];
    s.subscribe((m) => got.push(m));
    const m = {
      type: 'subscribed',
      ts: '',
      data: { topics: [], filtered: false, overflow: false, extra: 1 },
    };
    sockets[0].onmessage?.({ data: JSON.stringify(m) });
    expect(got).toEqual([m]);
    s.stop();
  });
});
