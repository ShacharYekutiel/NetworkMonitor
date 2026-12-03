import { describe, expect, it } from 'vitest';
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
