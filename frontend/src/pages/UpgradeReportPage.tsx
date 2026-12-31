// [1.11 F] /upgrade-report (admins): what the upgrade to 1.11 did (design-1.11 §3.7: "one admin
// event + a page"). Read-only; it lists what the report holds (names and ids only) and sends the
// admin to the device. Nothing here changes anything.
import { useQuery } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { ApiError } from '../api/client';
import { qkUpgradeReport, upgradeReport, type UpgradeReport } from '../api/upgradeReport';
import {
  Card,
  CountPill,
  Empty,
  ErrorBox,
  Loading,
  Ltr,
  Notice,
  PageHeader,
  Table,
  td,
  th,
} from '../components/ui';
import { formatDateTime } from '../lib/format';

function DeviceCell({ id, name }: { id: number; name: string }) {
  return (
    <Link to={`/devices/${id}`} className="text-accent-ink hover:underline">
      <bdi>{name}</bdi>
    </Link>
  );
}

function Section({
  id,
  title,
  count,
  head,
  children,
}: {
  id: string;
  title: string;
  count: number;
  head: string[];
  children: ReactNode;
}) {
  if (count === 0) return null;
  return (
    <div data-testid={`upgrade-${id}`}>
      <Card
        title={
          <span className="inline-flex items-center gap-2">
            {title} <CountPill n={count} />
          </span>
        }
        bodyClassName="p-0"
      >
        <Table>
          <thead>
            <tr>
              {head.map((h) => (
                <th key={h} className={th}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>{children}</tbody>
        </Table>
      </Card>
    </div>
  );
}

/** The summary rows: the key and its value on one line where they fit, the value under its key on a
 * phone (a two-column grid squeezed the values to one letter per line at 390 px). */
function SummaryList({ items }: { items: { k: string; v: ReactNode; testId?: string }[] }) {
  return (
    <dl className="m-0 grid gap-y-2.5 text-[14.5px]">
      {items.map((it) => (
        <div
          key={it.k}
          className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-0.5"
          data-testid={it.testId}
        >
          <dt className="text-ink-muted">{it.k}</dt>
          <dd className="m-0 min-w-0 break-words">
            <bdi>{it.v}</bdi>
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function UpgradeReportView({ r }: { r: UpgradeReport }) {
  const { t } = useTranslation();
  const reason = (code: string) =>
    code.startsWith('feature_off:')
      ? t('upgradeReport.reason.feature_off', { area: code.slice('feature_off:'.length) })
      : t(`upgradeReport.reason.${code}`, { defaultValue: code });
  const lc = r.links_created;
  return (
    <div className="space-y-4">
      <Notice>{t('upgradeReport.intro')}</Notice>
      <Card title={t('upgradeReport.summary')}>
        <SummaryList
          items={[
            {
              k: t('upgradeReport.linksCreated'),
              v: t('upgradeReport.linksCreatedValue', {
                count: lc.count,
                device: lc.device_templates,
                service: lc.service_templates,
              }),
              testId: 'upgrade-sum-links',
            },
            { k: t('upgradeReport.standalone'), v: r.standalone.count },
            { k: t('upgradeReport.pausedLinks'), v: r.paused_links.count },
            { k: t('upgradeReport.areaHolds'), v: r.area_holds.count },
            {
              k: t('upgradeReport.discovery'),
              v: t('upgradeReport.discoveryValue', {
                rules: r.discovery.rules,
                objects: r.discovery.objects,
              }),
            },
            { k: t('upgradeReport.notMapped'), v: r.discovery.sync_not_mapped.count },
            { k: t('upgradeReport.ambiguousKinds'), v: r.device_kinds.ambiguous.count },
            { k: t('upgradeReport.protectionExceptions'), v: r.protection_exceptions.count },
            { k: t('upgradeReport.cmdletsAccepted'), v: r.cmdlets_accepted.count },
          ]}
        />
      </Card>
      <Section
        id="links"
        title={t('upgradeReport.linksCreated')}
        count={lc.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.template'),
          t('upgradeReport.col.sensors'),
        ]}
      >
        {lc.items.map((x) => (
          <tr key={x.link_id}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              <Ltr>{x.template_id}</Ltr>
            </td>
            <td className={`${td} num`}>{x.sensors}</td>
          </tr>
        ))}
      </Section>
      <Section
        id="standalone"
        title={t('upgradeReport.standalone')}
        count={r.standalone.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.sensor'),
          t('upgradeReport.col.reason'),
        ]}
      >
        {r.standalone.items.map((x) => (
          <tr key={x.sensor_id}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              <Link to={`/sensors/${x.sensor_id}`} className="text-accent-ink hover:underline">
                <bdi>{x.name}</bdi>
              </Link>
            </td>
            <td className={td}>{reason(x.reason)}</td>
          </tr>
        ))}
      </Section>
      <Section
        id="paused"
        title={t('upgradeReport.pausedLinks')}
        count={r.paused_links.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.template'),
          t('upgradeReport.col.reason'),
        ]}
      >
        {r.paused_links.items.map((x) => (
          <tr key={x.link_id}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              <Ltr>{x.template_id}</Ltr>
            </td>
            <td className={td}>{reason(x.reason)}</td>
          </tr>
        ))}
      </Section>
      <Section
        id="holds"
        title={t('upgradeReport.areaHolds')}
        count={r.area_holds.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.what'),
          t('upgradeReport.col.area'),
        ]}
      >
        {r.area_holds.items.map((x, i) => (
          <tr key={`${x.kind}-${x.link_id ?? x.sensor_id ?? i}`}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              {x.kind === 'link' ? (
                <Ltr>{x.template_id ?? ''}</Ltr>
              ) : (
                <bdi>{x.sensor_name ?? t('upgradeReport.detachedSensor')}</bdi>
              )}
            </td>
            <td className={td}>{x.area ? <Ltr>{x.area}</Ltr> : '—'}</td>
          </tr>
        ))}
      </Section>
      <Section
        id="not-mapped"
        title={t('upgradeReport.notMapped')}
        count={r.discovery.sync_not_mapped.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.template'),
          t('upgradeReport.col.reason'),
        ]}
      >
        {r.discovery.sync_not_mapped.items.map((x) => (
          <tr key={`${x.device_id}-${x.template_id}`}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              <Ltr>{x.template_id}</Ltr>
            </td>
            <td className={td}>{reason(x.reason)}</td>
          </tr>
        ))}
      </Section>
      <Section
        id="kinds"
        title={t('upgradeReport.ambiguousKinds')}
        count={r.device_kinds.ambiguous.count}
        head={[
          t('upgradeReport.col.device'),
          t('upgradeReport.col.class'),
          t('upgradeReport.col.serverKind'),
        ]}
      >
        {r.device_kinds.ambiguous.items.map((x) => (
          <tr key={x.device_id}>
            <td className={td}>
              <DeviceCell id={x.device_id} name={x.device_name} />
            </td>
            <td className={td}>
              <Ltr>{x.device_class ?? '—'}</Ltr>
            </td>
            <td className={td}>
              <Ltr>{x.infra_kind ?? '—'}</Ltr>
            </td>
          </tr>
        ))}
      </Section>
      <Section
        id="exceptions"
        title={t('upgradeReport.protectionExceptions')}
        count={r.protection_exceptions.count}
        head={[
          t('upgradeReport.col.protection'),
          t('upgradeReport.col.area'),
          t('upgradeReport.col.from'),
        ]}
      >
        {r.protection_exceptions.items.map((x) => (
          <tr key={`${x.key}-${x.area}`}>
            <td className={td}>
              <Ltr>{x.key}</Ltr>
            </td>
            <td className={td}>
              <Ltr>{x.area}</Ltr>
            </td>
            <td className={td}>
              <Ltr>{x.from_key}</Ltr>
            </td>
          </tr>
        ))}
      </Section>
      <Section
        id="cmdlets"
        title={t('upgradeReport.cmdletsAccepted')}
        count={r.cmdlets_accepted.count}
        head={[t('upgradeReport.col.device'), t('upgradeReport.col.sensor')]}
      >
        {r.cmdlets_accepted.items.map((x) => (
          <tr key={x.sensor_id}>
            <td className={td}>
              <Link to={`/devices/${x.device_id}`} className="text-accent-ink hover:underline">
                <Ltr>{`#${x.device_id}`}</Ltr>
              </Link>
            </td>
            <td className={td}>
              <Link to={`/sensors/${x.sensor_id}`} className="text-accent-ink hover:underline">
                <Ltr>{`#${x.sensor_id}`}</Ltr>
              </Link>
            </td>
          </tr>
        ))}
      </Section>
    </div>
  );
}

export function UpgradeReportPage() {
  const { t } = useTranslation();
  const q = useQuery({ queryKey: qkUpgradeReport, queryFn: upgradeReport, retry: false });
  const none = q.error instanceof ApiError && q.error.status === 404;
  return (
    <div className="space-y-4" data-testid="upgrade-report">
      <PageHeader
        title={t('upgradeReport.title', { version: q.data?.version ?? '1.11' })}
        subtitle={
          q.data ? t('upgradeReport.when', { at: formatDateTime(q.data.created_at) }) : undefined
        }
      />
      {q.isLoading && <Loading />}
      {none ? (
        <Card>
          <Empty>{t('upgradeReport.none')}</Empty>
        </Card>
      ) : (
        <ErrorBox error={q.error} />
      )}
      {q.data && <UpgradeReportView r={q.data} />}
    </div>
  );
}
