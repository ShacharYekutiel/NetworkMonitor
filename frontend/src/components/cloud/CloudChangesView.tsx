// [1.10] The Changes tab of /cloud: change records newest first (GET /api/cloud/changes), a kind
// filter and "Load more" with the server's cursor.
import { useState } from 'react';
import { useInfiniteQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import { AWS_CHANGE_KINDS, type AwsResourceChangeKind } from '../../api/typesAwsInventory';
import { formatDateTime } from '../../lib/format';
import { Button, Card, Empty, ErrorBox, Field, Loading, Ltr, Select } from '../ui';
import { ChangeSummary, KindChip } from './CloudResourcePanel';

export const CHANGES_LIMIT = 50;

export function CloudChangesView() {
  const { t } = useTranslation();
  const [kind, setKind] = useState<AwsResourceChangeKind | ''>('');
  const base = { kind: kind || undefined, limit: CHANGES_LIMIT };
  const q = useInfiniteQuery({
    queryKey: qkAwsInventory.changes(base),
    queryFn: ({ pageParam }) =>
      endpointsAwsInventory.changes({ ...base, cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  const typeName = (x: string) => t(`cloud.nodeType.${x}`, { defaultValue: x });

  return (
    <div className="grid min-w-0 gap-4" data-testid="cloud-changes">
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,14rem)]">
        <Field label={t('cloud.filter.kind')} help="help.cloud.kind">
          <Select
            value={kind}
            data-testid="chg-kind"
            onChange={(e) => setKind(e.target.value as AwsResourceChangeKind | '')}
          >
            <option value="">{t('cloud.filter.allKinds')}</option>
            {AWS_CHANGE_KINDS.map((k) => (
              <option key={k} value={k}>
                {t(`cloud.kind.${k}`)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <Card bodyClassName="p-0">
        {q.isLoading ? (
          <div className="p-5">
            <Loading />
          </div>
        ) : q.error ? (
          <div className="p-5">
            <ErrorBox error={q.error} />
          </div>
        ) : items.length === 0 ? (
          <div className="p-5">
            <Empty>{t('cloud.changes.empty')}</Empty>
          </div>
        ) : (
          <ul className="m-0 list-none p-0">
            {items.map((c) => (
              <li
                key={c.id}
                data-change={c.id}
                className="grid min-w-0 gap-1 border-b border-line px-5 py-3 last:border-b-0"
              >
                <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
                  <KindChip kind={c.kind} />
                  <span className="text-sm text-ink-muted">{typeName(c.type)}</span>
                  {c.name && <Ltr className="min-w-0 break-words font-medium">{c.name}</Ltr>}
                  <Ltr className="min-w-0 break-all text-xs text-ink-muted">{c.resource_id}</Ltr>
                  <span className="ms-auto whitespace-nowrap text-xs tabular-nums text-ink-muted">
                    {formatDateTime(c.time)}
                  </span>
                </div>
                <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
                  <Ltr className="text-xs text-ink-subtle">
                    {c.account_id} · {c.region}
                  </Ltr>
                  <ChangeSummary change={c.change} />
                </div>
              </li>
            ))}
          </ul>
        )}
        {q.hasNextPage && (
          <div className="border-t border-line px-5 py-3">
            <Button
              size="sm"
              onClick={() => void q.fetchNextPage()}
              disabled={q.isFetchingNextPage}
              data-testid="chg-more"
            >
              {t('cloud.changes.loadMore')}
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
}
