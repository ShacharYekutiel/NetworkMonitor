// [1.10 fix] One natural order for port / interface lists (port list, "Add sensor" interface
// picker, apply-template interface list). The API keeps returning ifIndex order; the lists sort here.
//
// Order: names with a slot path (`1/0/1`, `Gi1/0/1`, `2/2/1`, `ethernet1/1`, `1/A1`, `xe-0/0/3`)
// first, by their numeric segments (member / module / port; a sub-interface `.100` right after
// its port), then the name; every other name (`1`, `Port 12`, `Vlan10`, `lag1`) after them in
// natural text order (`Vlan2` before `Vlan10`). ifIndex breaks ties.
import { portLabelSource } from './faceplate';

export type PortNamed = { if_index: number; name?: string | null; descr?: string | null };

const collator = new Intl.Collator('en', { numeric: true, sensitivity: 'base' });
/** The slot path: number, then one or more `/number` (a module letter allowed: `1/A1`). */
const SLOT = /(\d+)((?:\/[a-z]?\d+)+)(?:[.:](\d+))?/i;

type Key = { slot: number[] | null; sub: number; text: string };

function key(p: PortNamed): Key {
  const text = portLabelSource({ name: p.name ?? '', descr: p.descr ?? '' });
  const m = text.match(SLOT);
  if (!m) return { slot: null, sub: -1, text };
  const slot = [Number(m[1])];
  for (const seg of m[2].split('/').slice(1)) {
    const letter = /^[a-z]/i.test(seg) ? seg[0].toUpperCase().charCodeAt(0) - 64 : null;
    if (letter !== null) slot.push(letter, Number(seg.slice(1)));
    else slot.push(Number(seg));
  }
  return { slot, sub: m[3] === undefined ? -1 : Number(m[3]), text };
}

function compareKeys(a: Key, b: Key): number {
  if (a.slot && !b.slot) return -1;
  if (!a.slot && b.slot) return 1;
  if (a.slot && b.slot) {
    const n = Math.min(a.slot.length, b.slot.length);
    for (let i = 0; i < n; i++) if (a.slot[i] !== b.slot[i]) return a.slot[i] - b.slot[i];
    if (a.slot.length !== b.slot.length) return a.slot.length - b.slot.length;
    if (a.sub !== b.sub) return a.sub - b.sub;
  }
  return collator.compare(a.text, b.text);
}

/** The shared comparator: natural port-name order, ifIndex as the tie-break. */
export function comparePortNames(a: PortNamed, b: PortNamed): number {
  return compareKeys(key(a), key(b)) || a.if_index - b.if_index;
}

/** A sorted copy (the input is left as it is). Keys are computed once per item. */
export function sortByPortName<T extends PortNamed>(items: readonly T[]): T[] {
  return items
    .map((it) => ({ it, k: key(it) }))
    .sort((x, y) => compareKeys(x.k, y.k) || x.it.if_index - y.it.if_index)
    .map((x) => x.it);
}
