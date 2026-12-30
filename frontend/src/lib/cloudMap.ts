// [1.10] The cloud map page (`/cloud`, feature `cloud_inventory`): pure helpers — the colour of an
// AWS state, the layered layout of the structure graph, the VPC expand set, and the generic
// rendering of a resource's `data` and of a change record. Unit-tested.
import type { Status } from '../api/types';
import type { CloudAccount, CloudGraphEdge, CloudGraphNode } from '../api/typesAwsInventory';

const UP = new Set([
  'available',
  'active',
  'attached',
  'associated',
  'in-use',
  'running',
  'ok',
  'provisioned',
]);
const WARN = new Set([
  'pending',
  'pending-acceptance',
  'provisioning',
  'initiating-request',
  'creating',
  'attaching',
  'detaching',
  'modifying',
  'initiating',
  'stopping',
  'shutting-down',
  'rebooting',
  'deleting',
  'rejecting',
]);
const PAUSED = new Set(['stopped', 'detached', 'disabled']);
const DOWN = new Set(['deleted', 'failed', 'rejected', 'expired', 'terminated', 'down', 'error']);

/** The status colour of an AWS state (null / unknown words: `unknown`). */
export function stateStatus(state: string | null | undefined): Status {
  if (!state) return 'unknown';
  const s = state.toLowerCase();
  if (UP.has(s)) return 'up';
  if (WARN.has(s)) return 'warning';
  if (PAUSED.has(s)) return 'paused';
  if (DOWN.has(s)) return 'down';
  return 'unknown';
}

/** `vpc:vpc-0abc` → `vpc-0abc` (the `expand=` value of a VPC node). */
export function vpcIdOfNode(n: Pick<CloudGraphNode, 'id' | 'type'>): string | null {
  return n.type === 'vpc' && n.id.startsWith('vpc:') ? n.id.slice(4) : null;
}

/** Adds or removes a VPC from the expand list (kept sorted: a stable query key). */
export function toggleExpand(expand: readonly string[], vpcId: string): string[] {
  return expand.includes(vpcId)
    ? expand.filter((v) => v !== vpcId)
    : [...expand, vpcId].sort((a, b) => a.localeCompare(b));
}

/** Regions an account reads: its list, else (all regions) those its last refresh saw. */
export function accountRegions(a: CloudAccount): string[] {
  const own = a.all_regions ? [] : a.regions;
  return [...new Set([...own, ...Object.keys(a.status?.regions ?? {})])].sort();
}

/** Region filter options for the selected account (every account when none). */
export function regionOptions(accounts: CloudAccount[], accountId: string): string[] {
  const list = accountId ? accounts.filter((a) => a.account_id === accountId) : accounts;
  return [...new Set(list.flatMap(accountRegions))].sort();
}

// --- layout

/** Order of node types among siblings (gateways next to the subnets, boundary nodes last). */
const TYPE_ORDER: Record<string, number> = {
  account: 0,
  vpc: 1,
  tgw: 2,
  igw: 3,
  egress_only_igw: 4,
  subnet: 5,
  nat_gateway: 6,
  tgw_attachment: 7,
  peering: 8,
  instance: 9,
  eni: 10,
  internet: 11,
  external: 12,
};

export const SLOT_W = 170;
export const LEVEL_H = 130;

export type Placed = { id: string; x: number; y: number; depth: number };

/**
 * A layered tree layout: every account is a root; each node hangs under the first node that
 * reaches it breadth-first (account → VPC → subnet → ENI, gateways under their VPC, boundary
 * nodes under the gateway or peering that leads to them). Leaves take one slot each, a parent
 * sits centred above its children. Nodes no account reaches form further roots. Deterministic.
 */
export function layoutGraph(nodes: CloudGraphNode[], edges: CloudGraphEdge[]): Placed[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const adj = new Map<string, string[]>();
  for (const e of edges) {
    if (!byId.has(e.source) || !byId.has(e.target)) continue;
    (adj.get(e.source) ?? adj.set(e.source, []).get(e.source)!).push(e.target);
    (adj.get(e.target) ?? adj.set(e.target, []).get(e.target)!).push(e.source);
  }
  const order = (a: string, b: string) => {
    const na = byId.get(a)!;
    const nb = byId.get(b)!;
    return (
      (TYPE_ORDER[na.type] ?? 99) - (TYPE_ORDER[nb.type] ?? 99) ||
      na.label.localeCompare(nb.label) ||
      a.localeCompare(b)
    );
  };
  const children = new Map<string, string[]>();
  const depth = new Map<string, number>();
  const roots: string[] = [];
  const visit = (root: string) => {
    roots.push(root);
    depth.set(root, 0);
    const queue = [root];
    while (queue.length) {
      const cur = queue.shift()!;
      const next = [...(adj.get(cur) ?? [])].filter((n) => !depth.has(n)).sort(order);
      for (const n of next) {
        if (depth.has(n)) continue;
        depth.set(n, depth.get(cur)! + 1);
        (children.get(cur) ?? children.set(cur, []).get(cur)!).push(n);
        queue.push(n);
      }
    }
  };
  const accounts = nodes.filter((n) => n.type === 'account').map((n) => n.id);
  for (const a of accounts.sort(order)) if (!depth.has(a)) visit(a);
  for (const n of [...nodes.map((x) => x.id)].sort(order)) if (!depth.has(n)) visit(n);

  const out: Placed[] = [];
  let slot = 0;
  // iterative post-order: x of a parent = middle of its children's span
  const place = (root: string) => {
    const stack: { id: string; done: boolean }[] = [{ id: root, done: false }];
    const xs = new Map<string, number>();
    while (stack.length) {
      const top = stack.pop()!;
      const kids = children.get(top.id) ?? [];
      if (!top.done && kids.length) {
        stack.push({ id: top.id, done: true });
        for (let i = kids.length - 1; i >= 0; i--) stack.push({ id: kids[i], done: false });
        continue;
      }
      const x = kids.length ? (xs.get(kids[0])! + xs.get(kids[kids.length - 1])!) / 2 : slot++;
      xs.set(top.id, x);
      const d = depth.get(top.id) ?? 0;
      out.push({ id: top.id, x: x * SLOT_W, y: d * LEVEL_H, depth: d });
    }
    slot += 0.5; // a little air between separate trees
  };
  for (const r of roots) place(r);
  return out;
}

// --- generic rendering of `data` and of a change

export type DataEntry = { key: string; value: string; nested: boolean };

/** `data` as key / value lines: scalars as text, objects and lists as compact JSON. */
export function dataEntries(
  data: Record<string, unknown> | null | undefined,
  max = 24,
): DataEntry[] {
  if (!data || typeof data !== 'object') return [];
  return Object.entries(data)
    .slice(0, max)
    .map(([key, v]) => {
      if (v === null || v === undefined) return { key, value: '—', nested: false };
      if (typeof v === 'object') return { key, value: JSON.stringify(v), nested: true };
      return { key, value: String(v), nested: false };
    });
}

/** The keys a change record touched (its summary); `max` shown, the rest counted. */
export function changeKeys(change: unknown, max = 6): { keys: string[]; more: number } {
  if (!change || typeof change !== 'object' || Array.isArray(change)) return { keys: [], more: 0 };
  const all = Object.keys(change as Record<string, unknown>);
  return { keys: all.slice(0, max), more: Math.max(0, all.length - max) };
}

/** A short node caption: the name part of `name (id)`, cut to `max` characters. */
export function shortLabel(label: string, max = 22): string {
  const m = /^(.*) \(([^()]+)\)$/.exec(label);
  const base = m ? m[1] : label;
  return base.length > max ? `${base.slice(0, max - 1)}…` : base;
}
