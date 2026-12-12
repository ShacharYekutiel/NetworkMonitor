// [1.10] One inventory resource in a side panel (GET /api/cloud/resources/{id}): its fields,
// CIDRs, state, the stored `data` rendered generically, its live children (each opens in the same
// panel) and its last changes.
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import type { AwsResourceChangeKind } from '../../api/typesAwsInventory';
import { changeKeys, dataEntries, stateStatus } from '../../lib/cloudMap';
import { formatDateTime } from '../../lib/format';
import { Drawer } from '../Drawer';
import { cx, ErrorBox, KeyValue, Loading, Ltr, TAG, TAG_TONE } from '../ui';

const KIND_TONE: Record<AwsResourceChangeKind, keyof typeof TAG_TONE> = {
  created: 'up',
  updated: 'accent',
  deleted: 'down',
};
const STATE_TONE: Record<string, keyof typeof TAG_TONE> = {
  up: 'up',
  warning: 'warning',
  down: 'down',
  paused: 'paused',
  unknown: 'neutral',
  unreachable: 'down',
};

export function KindChip({ kind }: { kind: AwsResourceChangeKind }) {
  const { t } = useTranslation();
  return (
    <span className={cx(TAG, TAG_TONE[KIND_TONE[kind] ?? 'neutral'])} data-kind={kind}>
      {t(`cloud.kind.${kind}`, { defaultValue: kind })}
    </span>
  );
}

/** The AWS state as read (Latin), tinted by its status colour. */
export function StateChip({ state }: { state: string | null }) {
  if (!state) return <span className="text-ink-subtle">—</span>;
  return (
    <span className={cx(TAG, TAG_TONE[STATE_TONE[stateStatus(state)]])}>
      <Ltr>{state}</Ltr>
    </span>
  );
}

export function ChangeSummary({ change }: { change: unknown }) {
  const { t } = useTranslation();
  const { keys, more } = changeKeys(change);
  if (!keys.length) return null;
  return (
    <span className="min-w-0 break-words text-[13px] text-ink-muted">
      <Ltr>{keys.join(', ')}</Ltr>
      {more > 0 && <> {t('cloud.changes.more', { count: more })}</>}
    </span>
  );
}

export function CloudResourcePanel({
  id,
  onOpen,
  onClose,
}: {
  id: number | null;
  /** open another resource (a child) in the panel */
  onOpen: (id: number) => void;
  onClose: () => void;
}) {
  const { t } = useTranslation();
  const q = useQuery({
    queryKey: qkAwsInventory.resource(id ?? 0),
    queryFn: () => endpointsAwsInventory.resource(id!),
    enabled: id != null,
  });
  const r = q.data;
  const typeName = (type: string) => t(`cloud.nodeType.${type}`, { defaultValue: type });
  return (
    <Drawer
      open={id != null}
      onClose={onClose}
      testId="cloud-resource-panel"
      title={r ? <Ltr>{r.name || r.resource_id}</Ltr> : t('cloud.panel.title')}
    >
      {q.isLoading ? (
        <Loading />
      ) : q.error ? (
        <ErrorBox error={q.error} />
      ) : r ? (
        <div className="grid min-w-0 gap-6">
          <KeyValue
            items={[
              { k: t('cloud.field.type'), v: typeName(r.type) },
              { k: t('cloud.field.resourceId'), v: <Ltr>{r.resource_id}</Ltr> },
              { k: t('cloud.field.name'), v: r.name ? <Ltr>{r.name}</Ltr> : '—' },
              { k: t('cloud.field.state'), v: <StateChip state={r.state} /> },
              { k: t('cloud.field.account'), v: <Ltr>{r.account_id}</Ltr> },
              { k: t('cloud.field.region'), v: <Ltr>{r.region}</Ltr> },
              ...(r.vpc_id ? [{ k: 'VPC', v: <Ltr>{r.vpc_id}</Ltr> }] : []),
              ...(r.parent_id ? [{ k: t('cloud.field.parent'), v: <Ltr>{r.parent_id}</Ltr> }] : []),
              {
                k: t('cloud.field.cidrs'),
                v: r.cidrs.length ? (
                  <span className="inline-grid justify-items-end gap-0.5" data-testid="panel-cidrs">
                    {r.cidrs.map((c) => (
                      <Ltr key={c}>{c}</Ltr>
                    ))}
                  </span>
                ) : (
                  '—'
                ),
              },
              { k: t('cloud.field.firstSeen'), v: formatDateTime(r.first_seen) },
              { k: t('cloud.field.lastSeen'), v: formatDateTime(r.last_seen) },
              ...(r.deleted_at
                ? [{ k: t('cloud.field.deletedAt'), v: formatDateTime(r.deleted_at) }]
                : []),
            ]}
          />

          {dataEntries(r.data).length > 0 && (
            <section>
              <h3 className="mb-2 text-[15px] font-semibold">{t('cloud.panel.details')}</h3>
              <dl className="m-0 grid gap-2 text-[13.5px]" data-testid="panel-data">
                {dataEntries(r.data).map((d) => (
                  <div key={d.key} className="grid min-w-0 gap-0.5">
                    <dt className="text-ink-muted">
                      <Ltr>{d.key}</Ltr>
                    </dt>
                    <dd className="m-0 min-w-0">
                      {d.nested ? (
                        <code
                          dir="ltr"
                          className="block max-h-40 overflow-auto whitespace-pre-wrap break-all rounded-md bg-surface-sunken px-2 py-1 text-left font-mono text-xs"
                        >
                          {d.value}
                        </code>
                      ) : (
                        <Ltr className="break-all">{d.value}</Ltr>
                      )}
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          )}

          <section>
            <h3 className="mb-2 text-[15px] font-semibold">{t('cloud.panel.children')}</h3>
            {r.children.length === 0 ? (
              <p className="m-0 text-sm text-ink-muted">{t('cloud.panel.noChildren')}</p>
            ) : (
              <ul className="m-0 grid list-none gap-1 p-0" data-testid="panel-children">
                {r.children.map((c) => (
                  <li key={c.id} className="min-w-0">
                    <button
                      type="button"
                      onClick={() => onOpen(c.id)}
                      className="flex w-full min-w-0 items-center gap-2 rounded-md px-2 py-1.5 text-start text-sm hover:bg-surface-hover"
                    >
                      <span className="shrink-0 text-ink-muted">{typeName(c.type)}</span>
                      <Ltr className="min-w-0 flex-1 truncate">
                        {c.name ? `${c.name} (${c.resource_id})` : c.resource_id}
                      </Ltr>
                      <StateChip state={c.state} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <h3 className="mb-2 text-[15px] font-semibold">{t('cloud.panel.changes')}</h3>
            {r.changes.length === 0 ? (
              <p className="m-0 text-sm text-ink-muted">{t('cloud.panel.noChanges')}</p>
            ) : (
              <ul className="m-0 grid list-none gap-2 p-0" data-testid="panel-changes">
                {r.changes.map((c, i) => (
                  <li key={`${c.time}-${i}`} className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="text-[13px] tabular-nums text-ink-muted">
                      {formatDateTime(c.time)}
                    </span>
                    <KindChip kind={c.kind} />
                    <ChangeSummary change={c.change} />
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      ) : null}
    </Drawer>
  );
}
