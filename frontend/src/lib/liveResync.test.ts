import { QueryClient, QueryObserver } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { isLiveQuery, refetchLive, Resyncer } from './liveResync';

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } });
}

const tick = () => new Promise((r) => setTimeout(r, 0));

async function until(cond: () => boolean) {
  for (let i = 0; i < 50 && !cond(); i++) await tick();
}

/** An active (observed) query, as a mounted component has, counting its fetches. */
function shown(qc: QueryClient, key: unknown[], fn?: () => Promise<number>) {
  const counter = { n: 0 };
  const obs = new QueryObserver(qc, {
    queryKey: key,
    queryFn: fn ?? (async () => (counter.n += 1)),
  });
  const off = obs.subscribe(() => {});
  return { counter, off };
}

describe('[ws-burst] live queries', () => {
  it('everything shown is live except probes, previews, searches and static lists', () => {
    for (const k of [
      ['tree'],
      ['dashboard'],
      ['events', {}],
      ['device-incidents'],
      ['notification-log', {}],
      ['incidents'],
      ['overview-map'],
      ['syslog', {}],
      ['alertRules'],
      ['alertRules', 'existing', 3],
    ])
      expect(isLiveQuery(k)).toBe(true);
    for (const k of [
      ['mac-search', { q: 'aa' }],
      ['snmpInterfaces', 3],
      ['apply-interfaces', 3, 't'],
      ['chat-ack-resolve', 'tok'],
      ['alertRules', 'scopePreview', {}],
      ['sensorTypes'],
    ])
      expect(isLiveQuery(k)).toBe(false);
  });

  it('refetchLive refetches the shown live queries the old reconnect list missed', async () => {
    const qc = client();
    const events = shown(qc, ['events', {}]);
    const incidents = shown(qc, ['device-incidents']);
    const search = shown(qc, ['mac-search', { q: 'x' }]);
    await until(() => [events, incidents, search].every((x) => x.counter.n === 1));
    await tick();
    await refetchLive(qc);
    expect(events.counter.n).toBe(2);
    expect(incidents.counter.n).toBe(2);
    expect(search.counter.n).toBe(1); // the user re-runs a search
    [events, incidents, search].forEach((x) => x.off());
  });

  it('a burst of resyncs costs at most two refetches and reports catching up', async () => {
    const qc = client();
    let fetches = 0;
    const pending: (() => void)[] = [];
    const tree = shown(
      qc,
      ['tree'],
      () =>
        new Promise<number>((r) => {
          fetches += 1;
          pending.push(() => r(fetches));
        }),
    );
    await until(() => pending.length === 1);
    pending.shift()!();
    await tick();
    const states: boolean[] = [];
    const rs = new Resyncer(qc, (b) => states.push(b));
    rs.request();
    rs.request();
    rs.request();
    expect(states).toEqual([true]);
    await until(() => pending.length === 1);
    pending.shift()!();
    await until(() => pending.length === 1);
    pending.shift()!();
    await until(() => states.length === 2);
    expect(fetches).toBe(3); // first load + one refetch + one more for the resyncs meanwhile
    expect(states).toEqual([true, false]);
    rs.dispose();
    tree.off();
  });
});
