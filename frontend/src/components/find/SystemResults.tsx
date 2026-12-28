// [idea-S2] Find › "Across the system": the devices, vCenter VMs / ESXi hosts, Windows servers and AWS
// inventory that match an IP or a name. Shown only while an infra area or the AWS inventory is ON
// (FindPage decides); each part only while its own feature is ON (the server leaves it out).
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import {
  findApi,
  isCloudRef,
  qkf,
  type FindCloudRef,
  type FindCloudRow,
  type FindDevice,
  type FindVsphere,
} from '../../api/find';
import { useInfraT } from '../../i18n/infra';
import { isIp } from '../../lib/logs';
import { Card, cx, Empty, ErrorBox, Loading, TAG, TAG_TONE } from '../ui';

const ROW = 'flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-2';
const LINK = 'font-medium text-ink hover:underline';

function Section({
  title,
  count,
  truncated,
  children,
  testId,
}: {
  title: string;
  count: number;
  truncated: boolean;
  children: React.ReactNode;
  testId: string;
}) {
  const ti = useInfraT();
  if (!count) return null;
  return (
    <section className="min-w-0" data-testid={testId}>
      <h3 className="m-0 mb-1 text-[13px] font-medium text-ink-muted">
        {title} · {count}
        {truncated && <span className="ms-2 text-ink-subtle">{ti('find2.truncated')}</span>}
      </h3>
      <ul className="m-0 list-none divide-y divide-line p-0">{children}</ul>
    </section>
  );
}

function DeviceRow({ d }: { d: FindDevice }) {
  const ti = useInfraT();
  return (
    <li className={ROW}>
      <Link to={`/devices/${d.id}`} className={LINK}>
        <bdi dir="auto">{d.name}</bdi>
      </Link>
      <span className="num text-xs text-ink-muted">
        <bdi dir="ltr">{d.host}</bdi>
      </span>
      {d.windows_server && (
        <span className={cx(TAG, TAG_TONE.accent)} title={d.os ?? undefined}>
          {ti('find2.windowsServer')}
        </span>
      )}
      {d.group_name && (
        <span className="text-xs text-ink-subtle">
          <bdi dir="auto">{d.group_name}</bdi>
        </span>
      )}
    </li>
  );
}

function VsphereRow({ o }: { o: FindVsphere }) {
  const ti = useInfraT();
  // a promoted VM / host has its own device page; else the VM list (by name) or the vCenter page
  const to =
    o.device_id !== null
      ? `/devices/${o.device_id}`
      : o.type === 'vm'
        ? `/infra/vms?q=${encodeURIComponent(o.name)}`
        : `/devices/${o.source_device_id}`;
  return (
    <li className={ROW}>
      <Link to={to} className={LINK}>
        <bdi dir="auto">{o.name}</bdi>
      </Link>
      <span className={cx(TAG, TAG_TONE.neutral)}>{ti(`find2.type.${o.type}`)}</span>
      {o.ip && (
        <span className="num text-xs text-ink-muted">
          <bdi dir="ltr">{o.ip}</bdi>
        </span>
      )}
      <span className="text-xs text-ink-subtle">{ti('find2.via', { name: o.source_name })}</span>
    </li>
  );
}

function CloudRefRow({ c }: { c: FindCloudRef }) {
  const ti = useInfraT();
  return (
    <li className={ROW}>
      <span className="font-medium">
        <bdi dir="auto">{c.name ?? c.owner_id ?? c.eni_id ?? '—'}</bdi>
      </span>
      <span className={cx(TAG, TAG_TONE.neutral)}>{ti('find2.aws')}</span>
      {c.owner_id && (
        <span className="num text-xs text-ink-muted">
          <bdi dir="ltr">{c.owner_id}</bdi>
        </span>
      )}
      <span className="num text-xs text-ink-subtle">
        <bdi dir="ltr">
          {[c.vpc_id, c.subnet_id, c.region, c.account_id].filter(Boolean).join(' · ')}
        </bdi>
      </span>
      {c.deleted_at && <span className={cx(TAG, TAG_TONE.paused)}>{ti('find2.deleted')}</span>}
      {c.resource_pk != null && (
        <Link
          to={`/cloud?tab=resources&resource=${c.resource_pk}`}
          className="text-xs text-accent-ink hover:underline"
          data-testid="find-cloud-link"
        >
          {ti('find2.openCloud')}
        </Link>
      )}
    </li>
  );
}

function CloudRowItem({ c }: { c: FindCloudRow }) {
  return (
    <li className={ROW}>
      <Link to={`/cloud?tab=resources&resource=${c.id}`} className={LINK}>
        <bdi dir="auto">{c.name ?? c.resource_id}</bdi>
      </Link>
      <span className={cx(TAG, TAG_TONE.neutral)}>{c.type}</span>
      <span className="num text-xs text-ink-subtle">
        <bdi dir="ltr">
          {[c.resource_id, c.vpc_id, c.region, c.account_id].filter(Boolean).join(' · ')}
        </bdi>
      </span>
    </li>
  );
}

export function SystemResults({ term }: { term: string }) {
  const ti = useInfraT();
  const q = useQuery({
    queryKey: qkf.objects(term),
    queryFn: () => findApi.objects(term),
    enabled: term.trim().length > 0,
    retry: false,
  });
  if (q.isLoading) return <Loading />;
  if (q.error) return <ErrorBox error={q.error} />;
  if (!q.data) return null;
  const { devices, vsphere, cloud } = q.data.parts;
  const total = devices.items.length + (vsphere?.items.length ?? 0) + (cloud?.items.length ?? 0);
  const isIpQuery = !!q.data.query.ip || isIp(term);
  return (
    <Card title={ti('find2.title')}>
      <div className="space-y-4" data-testid="find-system">
        {total === 0 && (
          <Empty>
            {ti('find2.none')}
            {/* 1.10: a device monitored by name matches an IP only through its ping sensor's
                last resolved address (api.md NET-251) — say so when an IP finds nothing */}
            {isIpQuery && (
              <p
                className="mx-auto mb-0 mt-2 max-w-[36rem] text-[13px] text-ink-subtle"
                data-testid="find-ip-hint"
              >
                {ti('find2.noneIpHint')}
              </p>
            )}
          </Empty>
        )}
        <Section
          title={ti('find2.devices')}
          count={devices.items.length}
          truncated={devices.truncated}
          testId="find-system-devices"
        >
          {devices.items.map((d) => (
            <DeviceRow key={d.id} d={d} />
          ))}
        </Section>
        {vsphere && (
          <Section
            title={ti('find2.vsphere')}
            count={vsphere.items.length}
            truncated={vsphere.truncated}
            testId="find-system-vsphere"
          >
            {vsphere.items.map((o) => (
              <VsphereRow key={o.id} o={o} />
            ))}
          </Section>
        )}
        {cloud && (
          <Section
            title={ti('find2.cloud')}
            count={cloud.items.length}
            truncated={cloud.truncated}
            testId="find-system-cloud"
          >
            {cloud.items.map((c, i) =>
              isCloudRef(c) ? (
                <CloudRefRow key={`${c.eni_id}-${i}`} c={c} />
              ) : (
                <CloudRowItem key={c.id} c={c} />
              ),
            )}
          </Section>
        )}
      </div>
    </Card>
  );
}
