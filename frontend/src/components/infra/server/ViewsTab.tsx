// [infra-F0] F0-F1: the Views tab — every view of every binding of the device as a table (cards on
// a phone), with search and cursor paging; address columns stay left-to-right.
import { useState } from 'react';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { infraApi, qkInfra, type Binding, type ViewPage } from '../../../api/infra';
import { useMinWidth } from '../../../hooks/media';
import { useInfraT } from '../../../i18n/infra';
import { StatusDot } from '../../dash/widgets/common';
import { l10n } from '../../dash/widgetUtil';
import { Button, Card, Empty, ErrorBox, Input, Loading, td, th } from '../../ui';
import { useBindings } from './ServerStrips';

function Cell({ v, address }: { v: string | number | boolean | null; address: boolean }) {
  if (v === null || v === undefined) return <span className="text-ink-subtle">—</span>;
  const text = typeof v === 'boolean' ? (v ? '✓' : '✗') : String(v);
  return address || typeof v === 'number' ? (
    <bdi dir="ltr" className="num">
      {text}
    </bdi>
  ) : (
    <bdi dir="auto">{text}</bdi>
  );
}


/** The rows of a ViewPage: a table, or cards on a phone (also the dashboard `table` widget over a view). */
export function ViewPageRows({ p, phone, kiosk }: { p: ViewPage; phone: boolean; kiosk?: boolean }) {
  const { i18n } = useTranslation();
  void kiosk;
  return phone ? (
          <ul className="m-0 grid list-none gap-2 p-0">
            {p.rows.map((r) => (
              <li key={r.instance_id} className="rounded-lg bg-chip px-3 py-2" data-testid="view-card">
                {p.columns.map((c, i) => (
                  <div key={c.field} className={i === 0 ? 'flex items-center gap-2 font-medium' : 'flex gap-2 text-[13px]'}>
                    {i === 0 && r.status && <StatusDot status={r.status} />}
                    {i > 0 && <span className="text-ink-subtle">{l10n(c.title, i18n.language)}</span>}
                    <Cell v={r.cells[c.field]} address={c.address} />
                  </div>
                ))}
              </li>
            ))}
          </ul>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-[13.5px]">
              <thead>
                <tr>
                  <th className={th} />
                  {p.columns.map((c) => (
                    <th key={c.field} className={th}>
                      {l10n(c.title, i18n.language)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {p.rows.map((r) => (
                  <tr key={r.instance_id} data-testid="view-row">
                    <td className={td}>{r.status && <StatusDot status={r.status} />}</td>
                    {p.columns.map((c) => (
                      <td key={c.field} className={td}>
                        <Cell v={r.cells[c.field]} address={c.address} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
}

export function ViewTable({ binding, view }: { binding: Binding; view: string }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const phone = !useMinWidth(640);
  const [cursor, setCursor] = useState<string | null>(null);
  const [q, setQ] = useState('');
  const params = { cursor, limit: 25, q: q.trim() || undefined };
  const page = useQuery({
    queryKey: qkInfra.view(binding.id, view, params),
    queryFn: () => infraApi.view(binding.id, view, params),
    placeholderData: keepPreviousData,
  });
  const p: ViewPage | undefined = page.data;
  const title = p ? l10n(p.title, i18n.language) : view;
  return (
    <Card title={<span dir="auto">{title}</span>} bodyClassName="p-0">
      <div data-testid="view-table" data-view={view} className="grid gap-2 p-3">
        <Input
          aria-label={ti('f0.views.search')}
          placeholder={ti('f0.views.search')}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setCursor(null);
          }}
          className="max-w-xs"
        />
        {page.isLoading ? (
          <Loading />
        ) : page.error ? (
          <ErrorBox error={page.error} />
        ) : !p?.rows.length ? (
          <p className="m-0 text-sm text-ink-muted">{ti('f0.views.empty')}</p>
        ) : (
          <ViewPageRows p={p} phone={phone} />
        )}
        {p && (
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12.5px] text-ink-muted">
            <span>
              {ti('f0.views.rows', { count: p.total })}
              {p.capped && ` · ${ti('f0.views.capped')}`}
            </span>
            {(p.prev_cursor || p.next_cursor) && (
              <span className="flex gap-2">
                <Button size="sm" disabled={!p.prev_cursor} onClick={() => setCursor(p.prev_cursor)}>
                  {ti('f0.views.prev')}
                </Button>
                <Button size="sm" disabled={!p.next_cursor} onClick={() => setCursor(p.next_cursor)}>
                  {ti('f0.views.next')}
                </Button>
              </span>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

export function ViewsTab({ deviceId }: { deviceId: number }) {
  const ti = useInfraT();
  const b = useBindings(deviceId);
  if (b.isLoading) return <Loading />;
  if (b.error) return <ErrorBox error={b.error} />;
  const items = (b.data?.items ?? []).filter((x) => x.view_ids.length);
  if (!items.length) return <Empty>{ti('f0.views.none')}</Empty>;
  return (
    <div className="grid gap-4" data-testid="views-tab">
      {items.flatMap((x) => x.view_ids.map((v) => <ViewTable key={`${x.id}/${v}`} binding={x} view={v} />))}
    </div>
  );
}
