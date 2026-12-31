// [1.11 cloud fixes] D: on the device page, the cloud resource(s) the device is linked to (H12: an
// inventory machine or gateway that created this device or joined it). Shown only while
// `cloud_inventory` is ON and a link exists: with the feature OFF nothing is fetched (the UI makes
// no /api/cloud call) and the page is as before.
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { endpointsAwsInventory, qkAwsInventory } from '../../api/endpointsAwsInventory';
import { useInfraFeature } from '../../hooks/infraFeatures';
import { formatDateTime } from '../../lib/format';
import { Card } from '../ui';

const PROVIDER: Record<string, string> = { aws: 'AWS' };

export function CloudLinkCard({ deviceId }: { deviceId: number }) {
  const { t } = useTranslation();
  const on = useInfraFeature('cloud_inventory').on;
  const q = useQuery({
    queryKey: qkAwsInventory.deviceLinks(deviceId),
    queryFn: () => endpointsAwsInventory.deviceLinks(deviceId),
    enabled: on,
    retry: false,
  });
  const items = q.data?.items ?? [];
  if (!on || items.length === 0) return null;
  return (
    <div data-testid="device-cloud-link">
      <Card title={t('cloudLink.title')}>
        <ul className="m-0 list-none space-y-3 p-0 text-sm">
          {items.map((r) => (
            <li
              key={`${r.provider}|${r.account_id}|${r.location}|${r.type}|${r.resource_id}`}
              data-resource={r.resource_id}
              data-gone={r.gone}
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">
                  <bdi>{r.name || r.resource_id}</bdi>
                </span>
                {r.gone && (
                  <span
                    className="rounded bg-status-down-soft px-1.5 text-xs font-medium text-status-down"
                    data-testid="device-cloud-link-gone"
                  >
                    {t('cloudLink.gone')}
                  </span>
                )}
              </div>
              <dl className="mt-1 grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-xs">
                <dt className="text-ink-muted">{t('cloudLink.resource')}</dt>
                <dd className="m-0 min-w-0">
                  {PROVIDER[r.provider] ?? r.provider} ·{' '}
                  {t(`cloudDevices.type.${r.type}`, { defaultValue: r.type })} ·{' '}
                  <bdi dir="ltr" className="break-all font-mono">
                    {r.resource_id}
                  </bdi>
                </dd>
                <dt className="text-ink-muted">{t('cloudLink.account')}</dt>
                <dd className="m-0 min-w-0">
                  {r.account_name && (
                    <>
                      <bdi>{r.account_name}</bdi>{' '}
                    </>
                  )}
                  <bdi dir="ltr" className="font-mono">
                    {r.account_id}
                  </bdi>{' '}
                  · <bdi dir="ltr">{r.location}</bdi>
                </dd>
                <dt className="text-ink-muted">{t('cloudLink.lastSeen')}</dt>
                <dd className="m-0" data-testid="device-cloud-link-seen">
                  {formatDateTime(r.last_seen)}
                </dd>
                <dt className="text-ink-muted">{t('cloudLink.how')}</dt>
                <dd className="m-0">{t(`cloudLink.link.${r.link}`)}</dd>
              </dl>
            </li>
          ))}
        </ul>
        <p className="mb-0 mt-3 text-xs">
          <Link to="/cloud?tab=resources" className="font-medium text-accent-ink hover:underline">
            {t('cloudLink.open')}
          </Link>
        </p>
      </Card>
    </div>
  );
}
