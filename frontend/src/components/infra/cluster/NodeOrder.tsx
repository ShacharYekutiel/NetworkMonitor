// [infra-S4] S4-F2: the node order editor of a cluster card (api.md § [infra-S4] `PUT
// /api/infra/clusters/{binding_id}/node-order` `{device_ids}`, a permutation of the member devices;
// architecture § IT.9.1: the first usable node in this order serves the cluster's queries). Reorder
// by dragging, by the up / down buttons, or with Alt+↑ / Alt+↓ on a focused row; Save sends the
// permutation built by the click; Reset returns to the stored order.
import { useState, type KeyboardEvent } from 'react';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { Button, cx } from '../../ui';

export type OrderItem = { id: number; name: string };

/** The stored order applied to the member devices: ids not in the order follow, by name. */
export function orderedMembers(order: number[], members: OrderItem[]): OrderItem[] {
  const byId = new Map(members.map((m) => [m.id, m]));
  const first = order.map((id) => byId.get(id)).filter((m): m is OrderItem => !!m);
  const rest = members
    .filter((m) => !order.includes(m.id))
    .sort((a, b) => a.name.localeCompare(b.name));
  return [...first, ...rest];
}

export function moveItem<T>(list: T[], from: number, to: number): T[] {
  if (from === to || from < 0 || to < 0 || from >= list.length || to >= list.length) return list;
  const out = [...list];
  const [x] = out.splice(from, 1);
  out.splice(to, 0, x);
  return out;
}

export function NodeOrder({
  members,
  order,
  canEdit,
  busy,
  onSave,
}: {
  members: OrderItem[];
  order: number[];
  canEdit: boolean;
  busy?: boolean;
  /** receives the permutation to send */
  onSave: (deviceIds: number[]) => void;
}) {
  const ti = useInfraT();
  const stored = orderedMembers(order, members);
  const [list, setList] = useState<OrderItem[] | null>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const cur = list ?? stored;
  const changed = cur.map((m) => m.id).join(',') !== stored.map((m) => m.id).join(',');
  const move = (from: number, to: number) => setList(moveItem(cur, from, to));
  const onKey = (e: KeyboardEvent<HTMLLIElement>, i: number) => {
    if (!e.altKey) return;
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      move(i, i - 1);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      move(i, i + 1);
    }
  };
  return (
    <section className="grid gap-2" data-testid="cluster-node-order">
      <h3 className="m-0 text-[15px] font-semibold">{ti('s4.card.orderTitle')}</h3>
      <p className="m-0 text-[13px] text-ink-muted">
        {ti('s4.card.orderHint')}
        {canEdit && <> {ti('s4.card.orderKeys')}</>}
      </p>
      <ol className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
        {cur.map((m, i) => (
          <li
            key={m.id}
            tabIndex={canEdit ? 0 : undefined}
            draggable={canEdit}
            onDragStart={() => setDrag(i)}
            onDragOver={(e) => canEdit && e.preventDefault()}
            onDrop={(e) => {
              e.preventDefault();
              if (drag !== null) move(drag, i);
              setDrag(null);
            }}
            onKeyDown={(e) => canEdit && onKey(e, i)}
            className={cx(
              'flex min-w-0 items-center gap-2 rounded-lg border border-line px-2.5 py-1.5',
              canEdit && 'cursor-grab focus:outline focus:outline-2 focus:outline-[var(--focus)]',
              drag === i && 'opacity-60',
            )}
            data-testid="cluster-order-item"
            data-id={m.id}
          >
            <span className="w-6 shrink-0 text-ink-muted">{formatNumber(i + 1, 0)}.</span>
            <bdi dir="ltr" className="min-w-0 flex-1 truncate">
              {m.name}
            </bdi>
            {canEdit && (
              <span className="flex gap-1">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={i === 0}
                  onClick={() => move(i, i - 1)}
                  aria-label={ti('s4.card.orderUp', { name: m.name })}
                  data-testid="cluster-order-up"
                >
                  ↑
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={i === cur.length - 1}
                  onClick={() => move(i, i + 1)}
                  aria-label={ti('s4.card.orderDown', { name: m.name })}
                  data-testid="cluster-order-down"
                >
                  ↓
                </Button>
              </span>
            )}
          </li>
        ))}
      </ol>
      {canEdit && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="primary"
            disabled={!changed}
            busy={busy}
            onClick={() => onSave(cur.map((m) => m.id))}
            data-testid="cluster-order-save"
          >
            {ti('s4.card.orderSave')}
          </Button>
          <Button
            size="sm"
            disabled={!changed}
            onClick={() => setList(null)}
            data-testid="cluster-order-reset"
          >
            {ti('s4.card.orderReset')}
          </Button>
        </div>
      )}
    </section>
  );
}
