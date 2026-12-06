// [infra-S7] S7-F3: the `sharepoint_server` sections of a server's page (architecture § IT.12.6:
// views `setup`, `services`, `app_pools`, `iis_sites`). One card per `sharepoint_server` binding:
// the setup row as facts (version, role, build month, farm identity — whatever the view's columns
// are), then each list view's first rows (problems first: the view's own default sort) with the
// count and a link to the whole table in the Views tab. Columns, titles and units are the
// server's (`ViewPage`), so nothing here names a template field. Nothing is requested while
// `infra_applications` is OFF.
import { useQueries, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { infraApi, qkInfra, type Binding, type ViewPage } from '../../../api/infra';
import { SHAREPOINT_FEATURE, SHAREPOINT_SERVER_TEMPLATE } from '../../../api/infraSharePoint';
import { useMinWidth } from '../../../hooks/media';
import { useInfraFeature } from '../../../hooks/infraFeatures';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { l10n } from '../../dash/widgetUtil';
import { StatusBadge } from '../../Status';
import { Card, ErrorBox, Loading } from '../../ui';
import { ForeignViewNotes, viewAnchor, ViewPageRows } from '../server/ViewsTab';

/** The server page's views, in order (IT.12.6); a view the binding does not have is skipped. */
export const SP_SERVER_VIEWS = ['setup', 'services', 'app_pools', 'iis_sites'] as const;
/** Rows shown per list on the page (the rest: the Views tab). */
export const SECTION_ROWS = 25;

/** The one-row `setup` view as label / value facts (the row's status, then each column). */
function SetupFacts({ p }: { p: ViewPage }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const r = p.rows[0];
  if (!r) return <p className="m-0 text-[13.5px] text-ink-muted">{ti('s7.server.notRead')}</p>;
  return (
    <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[13.5px]" data-testid="sp-server-setup">
      {r.status && (
        <>
          <dt className="text-ink-muted">{ti('s7.server.status')}</dt>
          <dd className="m-0">
            <StatusBadge status={r.status} />
          </dd>
        </>
      )}
      {p.columns
        .filter((c) => c.field !== 'status')
        .map((c) => {
          const v = r.cells[c.field];
          return (
            <div key={c.field} className="contents" data-field={c.field}>
              <dt className="text-ink-muted">{l10n(c.title, i18n.language)}</dt>
              <dd className="m-0 min-w-0 break-all">
                {v === null || v === undefined || v === '' ? (
                  <span className="text-ink-subtle">—</span>
                ) : (
                  <bdi dir="ltr">{typeof v === 'number' ? formatNumber(v) : String(v)}</bdi>
                )}
              </dd>
            </div>
          );
        })}
    </dl>
  );
}

function ListSection({ b, view, p, phone }: { b: Binding; view: string; p: ViewPage; phone: boolean }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  return (
    <section className="grid min-w-0 gap-1.5" data-testid="sp-server-section" data-view={view}>
      <h3 className="m-0 text-[15px] font-semibold" dir="auto">
        {l10n(p.title, i18n.language) || ti(`s7.server.view.${view}`)}
      </h3>
      {p.rows.length === 0 ? (
        <p className="m-0 text-[13.5px] text-ink-muted">{ti('f0.views.empty')}</p>
      ) : (
        <ViewPageRows p={p} phone={phone} />
      )}
      <ForeignViewNotes p={p} />
      <p className="m-0 text-[12.5px] text-ink-muted" data-testid="sp-server-more">
        {p.total > p.rows.length
          ? ti('s7.server.shown', { shown: formatNumber(p.rows.length, 0), total: formatNumber(p.total, 0) })
          : ti('f0.views.rows', { count: p.total })}{' '}
        <Link to={`?tab=views#${viewAnchor(b.id, view)}`} className="text-accent-ink underline underline-offset-2">
          {ti('s7.server.openViews')}
        </Link>
      </p>
    </section>
  );
}

function ServerCard({ b }: { b: Binding }) {
  const ti = useInfraT();
  const phone = !useMinWidth(640);
  const views = SP_SERVER_VIEWS.filter((v) => b.view_ids.includes(v));
  const qs = useQueries({
    queries: views.map((v) => {
      const q = { limit: SECTION_ROWS };
      return {
        queryKey: qkInfra.view(b.id, v, q),
        queryFn: () => infraApi.view(b.id, v, q),
        staleTime: 15_000,
      };
    }),
  });
  return (
    <Card title={ti('s7.server.title')}>
      <div className="grid gap-5" data-testid="sp-server-card" data-binding={b.id}>
        {views.length === 0 && <p className="m-0 text-[13.5px] text-ink-muted">{ti('s7.server.noViews')}</p>}
        {views.map((v, i) => {
          const q = qs[i];
          if (q.isLoading) return <Loading key={v} />;
          if (q.error) return <ErrorBox key={v} error={q.error} />;
          if (!q.data) return null;
          return v === 'setup' ? (
            <section key={v} className="grid gap-1.5" data-testid="sp-server-section" data-view={v}>
              <SetupFacts p={q.data} />
            </section>
          ) : (
            <ListSection key={v} b={b} view={v} p={q.data} phone={phone} />
          );
        })}
      </div>
    </Card>
  );
}

/** Every `sharepoint_server` card of a server device (nothing while OFF or without the binding). */
export function SharePointServerSections({ deviceId }: { deviceId: number }) {
  const on = useInfraFeature(SHAREPOINT_FEATURE).on;
  // the page's own bindings query (same key as the strips): only while the feature is ON
  const b = useQuery({
    queryKey: qkInfra.bindings(deviceId),
    queryFn: () => infraApi.bindings(deviceId),
    enabled: on,
  });
  if (!on) return null;
  const items = (b.data?.items ?? []).filter((x) => x.template_id === SHAREPOINT_SERVER_TEMPLATE);
  if (!items.length) return null;
  return (
    <>
      {items.map((x) => (
        <ServerCard key={x.id} b={x} />
      ))}
    </>
  );
}
