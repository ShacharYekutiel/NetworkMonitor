import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { endpoints, qk } from '../api/endpoints';
import type { FeatureName, Features, PublicSettings } from '../api/types';
import { featureTab, normalizeFeatures } from '../lib/features';
import { useAuth } from './auth';

/** [2b-3] Feature toggles from /api/settings/public (also before login); refetched on `features.changed`. */
export function useFeatures(): {
  features: Features;
  ldap: { domain: string; netbios_domain: string } | null;
  /** [3] SSO login options (null while the feature is OFF) */
  sso: NonNullable<PublicSettings['sso']>;
  loaded: boolean;
} {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  return {
    features: normalizeFeatures(q.data?.features),
    ldap: q.data?.ldap ?? null,
    sso: {
      kerberos: q.data?.sso?.kerberos ?? null,
      oidc: q.data?.sso?.oidc ?? null,
    },
    loaded: !!q.data,
  };
}

/**
 * [1.10.0 search, on-prem] The search for on-prem flows (setting `flows_device_search_enabled`,
 * OFF by default): `/api/settings/public` carries `flows_device_search: true` only while it is ON.
 */
export function useFlowsDeviceSearch(): boolean {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  return q.data?.flows_device_search === true;
}

/**
 * [1.10.0 search, exposure] The Internet exposure view of Flows › AWS (setting
 * `flows_exposure_enabled`, OFF by default): `/api/settings/public` carries `flows_exposure: true`
 * only while it is ON (and `aws_flow_logs` is ON).
 */
export function useFlowsExposure(): boolean {
  const q = useQuery({
    queryKey: qk.publicSettings,
    queryFn: endpoints.publicSettings,
    staleTime: 60_000,
  });
  return q.data?.flows_exposure === true;
}

export function useFeature(name: FeatureName): boolean {
  return useFeatures().features[name];
}

/**
 * One-line explanation for an entry point of a disabled feature, with a link to the settings tab
 * holding its switch (admins) or "Ask an administrator" (viewers).
 */
export function FeatureOffNotice({
  feature,
  className,
}: {
  feature: FeatureName | FeatureName[];
  className?: string;
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const list = Array.isArray(feature) ? feature : [feature];
  const names = list.map((f) => t(`features.name.${f}`)).join(' / ');
  const tab = featureTab(list[0]);
  return (
    <div
      role="note"
      data-testid="feature-off"
      className={`rounded-lg bg-chip px-4 py-3 text-sm text-ink ${className ?? ''}`}
    >
      {t('features.offLine', { name: names })}{' '}
      {isAdmin ? (
        <Link to={`/settings?tab=${tab}`} className="font-medium text-accent-ink hover:underline">
          {t('features.openSettings', { tab: t(`settings.tab.${tab}`) })}
        </Link>
      ) : (
        <span className="text-ink-muted">{t('features.askAdmin')}</span>
      )}
    </div>
  );
}
