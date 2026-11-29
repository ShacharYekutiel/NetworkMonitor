// [1.7.0] Owner finding (1.6.0): after "Back up now" the "Last result" turned to Changed live, but
// the new version appeared in the versions list only after a reload. The device's first version
// (result "ok", shown as Changed) is announced by `config_backup.update` alone; the versions
// list (device Config tab, global page card), the diffs and the search must refresh on it too.
import { afterEach, describe, expect, it } from 'vitest';
import { QueryClient, QueryObserver, type QueryKey } from '@tanstack/react-query';
import type { BackupStatus } from '../api/types3';
import type { WsMessage } from '../api/types';
import { qk3 } from '../api/endpoints3';
import { applyLiveMessage, InvalidationBatcher } from './liveCache';

const status = (over: Partial<BackupStatus> = {}): BackupStatus =>
  ({
    device_id: 7,
    device_name: 'sw',
    group_id: 1,
    eligible: true,
    reason: 'ok',
    mode: 'auto',
    driver: 'hpe_comware',
    driver_source: 'template',
    last_attempt_at: '2026-11-29T10:00:00Z',
    last_result: 'ok',
    last_error: null,
    last_message: null,
    last_trigger: 'manual',
    last_duration_ms: 900,
    last_success_at: '2026-11-29T10:00:00Z',
    last_change_at: null,
    consecutive_failures: 0,
    next_due_at: null,
    running: false,
    versions: 1,
    host_key: null,
    ...over,
  }) as BackupStatus;

const update = (s: BackupStatus) =>
  ({
    type: 'config_backup.update',
    ts: '',
    data: { device_id: s.device_id, status: s },
  }) as WsMessage;

let unsubs: (() => void)[] = [];
afterEach(() => {
  unsubs.forEach((u) => u());
  unsubs = [];
});

/** An active (observed) query that counts its fetches. */
async function watched(qc: QueryClient, key: QueryKey) {
  const n = { fetches: 0 };
  const obs = new QueryObserver(qc, {
    queryKey: key,
    queryFn: async () => {
      n.fetches += 1;
      return { items: [], total: 0, page: 1, page_size: 50 };
    },
    staleTime: Infinity,
  });
  unsubs.push(obs.subscribe(() => undefined));
  await qc.getQueryCache().find({ queryKey: key })!.promise;
  return n;
}

async function settle() {
  await new Promise((r) => setTimeout(r, 0));
}

describe('[1.7.0] config backup: the versions list follows the live messages', () => {
  it('a finished attempt refreshes the versions list, the diffs and the search', async () => {
    const qc = new QueryClient();
    const batch = new InvalidationBatcher(qc, 0);
    const tab = await watched(qc, qk3.configVersions(7, 1)); // device page Config tab / page card
    const diff = await watched(qc, qk3.configDiff(7, 3, null)); // a diff against the latest
    const search = await watched(qc, qk3.backupSearch({ q: 'vlan' }));
    const other = await watched(qc, qk3.configVersions(8, 1)); // another device: untouched
    applyLiveMessage(qc, update(status()), batch);
    batch.flush();
    await settle();
    expect(tab.fetches).toBe(2);
    expect(diff.fetches).toBe(2);
    expect(search.fetches).toBe(2);
    expect(other.fetches).toBe(1);
    // the status itself is set from the message (no request)
    expect(qc.getQueryData<BackupStatus>(qk3.deviceConfig(7))?.versions).toBe(1);
  });

  it('the start of an attempt (running) does not refetch the list', async () => {
    const qc = new QueryClient();
    const batch = new InvalidationBatcher(qc, 0);
    const tab = await watched(qc, qk3.configVersions(7, 1));
    applyLiveMessage(qc, update(status({ running: true })), batch);
    batch.flush();
    await settle();
    expect(tab.fetches).toBe(1);
  });

  it('unchanged and failed results refresh too (another tab, a scheduled run)', async () => {
    for (const last_result of ['unchanged', 'failed'] as const) {
      const qc = new QueryClient();
      const batch = new InvalidationBatcher(qc, 0);
      const tab = await watched(qc, qk3.configVersions(7, 2));
      applyLiveMessage(qc, update(status({ last_result, last_trigger: 'schedule' })), batch);
      batch.flush();
      await settle();
      expect(tab.fetches, last_result).toBe(2);
    }
  });
});
