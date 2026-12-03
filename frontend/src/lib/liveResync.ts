import type { QueryClient, QueryKey } from '@tanstack/react-query';

/**
 * [ws-burst] Queries that are not live server state: one-off probes, previews, searches the user
 * ran and static lists. A refetch would repeat a device probe or a search, or redeem a chat link
 * again, so neither a reconnect nor a `resync` refetches them.
 */
const NOT_LIVE = new Set<string>([
  'mac-search',
  'config-backups-search',
  'chat-ack-resolve',
  'snmpInterfaces',
  'snmpStorage',
  'apply-interfaces',
  'apply-replaces',
  'treeMovePreview',
  'existingProblemsDraft',
  'dependencySuggestions',
  'sensorTypes',
  'setupStatus',
]);

export function isLiveQuery(key: QueryKey): boolean {
  const head = key[0];
  if (typeof head !== 'string') return true;
  if (NOT_LIVE.has(head)) return false;
  return !(head === 'alertRules' && key[1] === 'scopePreview');
}

/**
 * Marks every live query stale and refetches the ones on screen (TanStack refetches only active
 * queries; the others refetch when they are next shown). Used after a reconnect (frames sent
 * while disconnected are not replayed) and on `resync` (the server dropped frames).
 */
export function refetchLive(qc: QueryClient): Promise<void> {
  return qc.invalidateQueries({ predicate: (q) => isLiveQuery(q.queryKey) });
}

/**
 * Runs `refetchLive` for `resync` frames: at most one refetch at a time, and one more after it
 * when another `resync` arrived meanwhile (a burst of resyncs costs at most two refetches).
 * `onState(true)` while catching up, `onState(false)` when done.
 */
export class Resyncer {
  private running = false;
  private again = false;
  private disposed = false;

  constructor(
    private readonly qc: QueryClient,
    private readonly onState: (catchingUp: boolean) => void,
  ) {}

  request(): void {
    if (this.disposed) return;
    if (this.running) {
      this.again = true;
      return;
    }
    this.running = true;
    this.onState(true);
    void this.loop();
  }

  private async loop(): Promise<void> {
    do {
      this.again = false;
      try {
        await refetchLive(this.qc);
      } catch {
        // a failed refetch leaves the query in its error state; the page shows it
      }
    } while (this.again && !this.disposed);
    this.running = false;
    if (!this.disposed) this.onState(false);
  }

  dispose(): void {
    this.disposed = true;
  }
}
