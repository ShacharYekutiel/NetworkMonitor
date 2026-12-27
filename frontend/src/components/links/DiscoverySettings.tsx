// [1.11 stage C] The settings that bound discovery (`GET /api/settings/discovery-rules`, one group, dup 3),
// read-only, on the device's Templates tab (admins; read only when opened). Each key links to where it is
// edited today: the infrastructure keys to their row of Settings › Features › limits (shown there while an
// infrastructure area is ON); the template keep-in-sync keys have no settings screen in this version (they
// are set with `PUT /api/settings`), and say so. No settings screen changes; no key is added.
import { useState } from 'react';
import { Link } from 'react-router';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qkRules, rulesApi, type DiscoverySetting } from '../../api/discoveryRules';
import { formatNumber } from '../../lib/format';
import { limitAnchor } from '../infra/settings/InfraLimits';
import { Loading } from '../ui';
import { RuleErrorBox } from './DiscoveryParts';

/** Keys edited on Settings › Features › limits today (the infrastructure limits rows). */
const ON_FEATURES = new Set([
  'infra_set_max_instances',
  'infra_instance_event_threshold',
  'infra_query_max_rows',
  'infra_inventory_removed_retention_days',
]);

function Row({ s }: { s: DiscoverySetting }) {
  const { t } = useTranslation();
  const n = (v: number | null) => (v === null ? '—' : formatNumber(v, 0));
  return (
    <li className="grid gap-0.5 border-t border-line py-1.5 first:border-t-0" data-setting={s.key}>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium">
          {t(`links.disc.setting.name.${s.key}`, { defaultValue: s.key })}
        </span>
        <span data-testid="discovery-setting-value">{n(s.value)}</span>
        <span className="text-xs text-ink-muted">
          {t('links.disc.setting.default', { value: n(s.default) })}
          {s.min !== null && s.max !== null && (
            <> · {t('links.disc.setting.range', { min: n(s.min), max: n(s.max) })}</>
          )}
        </span>
      </div>
      <div className="flex flex-wrap gap-x-2 text-xs text-ink-muted">
        <span>
          {t('links.disc.setting.appliesTo', {
            kinds: s.applies_to.map((k) => t(`links.disc.kind.${k}`)).join(', '),
          })}
        </span>
        {ON_FEATURES.has(s.key) ? (
          <Link
            to={`/settings?tab=features#${limitAnchor(s.key)}`}
            className="text-accent-ink underline underline-offset-2"
            data-testid="discovery-setting-link"
          >
            {t('links.disc.setting.editFeatures')}
          </Link>
        ) : (
          <span data-testid="discovery-setting-api">{t('links.disc.setting.editApi')}</span>
        )}
      </div>
    </li>
  );
}

function Body() {
  const q = useQuery({
    queryKey: qkRules.settings,
    queryFn: () => rulesApi.settings(),
    retry: false,
  });
  return (
    <>
      {q.isLoading && <Loading />}
      <RuleErrorBox error={q.error} />
      {q.data && (
        <ul className="m-0 mt-2 list-none p-0 text-[13px]">
          {q.data.items.map((s) => (
            <Row key={s.key} s={s} />
          ))}
        </ul>
      )}
    </>
  );
}

export function DiscoverySettings() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  return (
    <details
      className="rounded-xl bg-surface p-4 text-[13.5px] shadow-card"
      data-testid="discovery-settings"
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
    >
      <summary className="cursor-pointer font-medium">{t('links.disc.setting.title')}</summary>
      <p className="m-0 mt-1 text-xs text-ink-muted">{t('links.disc.setting.intro')}</p>
      {open && <Body />}
    </details>
  );
}
