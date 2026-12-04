// [dash-D1] [teams-T] Settings › Features: the section "Infrastructure and dashboards" with one
// switch per infrastructure toggle (D1-F12), from INFRA_FEATURE_NAMES. Written through
// PUT /api/settings like the network switches; OFF by default.
import { useEffect, useRef, useState } from 'react';
import { useLocation } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { Settings, SettingsInput } from '../../../api/types';
import { useInfraT } from '../../../i18n/infra';
import {
  INFRA_FEATURE_NAMES,
  INFRA_FEATURE_PARENT,
  INFRA_FEATURES_ANCHOR,
  infraFeaturesFromSettings,
  infraSettingKey,
  type InfraFeatureName,
} from '../../../lib/infraFeatures';
import { Toggle, useSaveSettings } from '../../features/common';
import { Card, cx, ErrorBox } from '../../ui';
import { InfraLimits } from './InfraLimits';
import { InfraProtections, INFRA_PROTECTIONS_ANCHOR } from './InfraProtections';

export function InfraFeatureSection({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const f = infraFeaturesFromSettings(settings);
  const save = useSaveSettings({ toast: false });
  const [pending, setPending] = useState<InfraFeatureName | null>(null);
  const [errors, setErrors] = useState<Partial<Record<InfraFeatureName, unknown>>>({});
  const ref = useRef<HTMLDivElement>(null);
  const { hash } = useLocation();

  // the feature-off page links here (`#infra-features`)
  useEffect(() => {
    if (hash === `#${INFRA_FEATURES_ANCHOR}`) ref.current?.scrollIntoView?.({ block: 'start' });
    if (hash === `#${INFRA_PROTECTIONS_ANCHOR}`)
      document.getElementById(INFRA_PROTECTIONS_ANCHOR)?.scrollIntoView?.({ block: 'start' });
  }, [hash]);

  const toggle = (name: InfraFeatureName, v: boolean) => {
    setPending(name);
    setErrors((e) => ({ ...e, [name]: null }));
    save.mutate({ [infraSettingKey(name)]: v } as unknown as SettingsInput, {
      onError: (e) => setErrors((x) => ({ ...x, [name]: e })),
      onSettled: () => setPending(null),
    });
  };

  return (
    <div ref={ref} id={INFRA_FEATURES_ANCHOR} className="scroll-mt-24">
      <Card title={ti('features.title')} bodyClassName="p-0">
        <p className="border-b border-line px-4 py-2 text-xs text-ink-muted">
          {ti('features.intro')}
        </p>
        <ul className="divide-y divide-line" data-testid="infra-features">
          {INFRA_FEATURE_NAMES.map((n) => {
            // [infra-S6] a dependent toggle sits under the one it needs, disabled while that is OFF
            const parent = INFRA_FEATURE_PARENT[n];
            const blocked = !!parent && !f[parent];
            return (
              <li
                key={n}
                className={cx('flex items-start gap-3 px-4 py-3', parent && 'ps-12')}
                data-feature={n}
                data-parent={parent}
              >
                <div className="pt-0.5">
                  <Toggle
                    checked={f[n]}
                    onChange={(v) => toggle(n, v)}
                    label={ti(`features.name.${n}`)}
                    busy={pending === n}
                    disabled={blocked}
                  />
                </div>
                <div className="min-w-0 flex-1 space-y-0.5">
                  <div className="flex flex-wrap items-baseline gap-2">
                    <span className="font-medium">{ti(`features.name.${n}`)}</span>
                    <span className={cx('text-xs', f[n] ? 'text-status-up' : 'text-ink-muted')}>
                      {f[n] ? t('features.on') : t('features.off')}
                    </span>
                  </div>
                  <p className="text-sm text-ink-muted">{ti(`features.desc.${n}`)}</p>
                  {blocked && (
                    <p className="text-xs text-ink-subtle" data-testid="feature-needs">
                      {ti('features.needs', { name: ti(`features.name.${parent}`) })}
                    </p>
                  )}
                  {!!errors[n] && <ErrorBox error={errors[n]} className="mt-1" />}
                </div>
              </li>
            );
          })}
        </ul>
        {/* [infra-F0] IT-X4: shown while any infra_* area toggle is ON */}
        {INFRA_FEATURE_NAMES.some((n) => n.startsWith('infra_') && f[n]) && (
          <>
            <InfraProtections settings={settings} />
            {/* IT-X7: collapsed, admins (this page is admin-only) */}
            <InfraLimits settings={settings} />
          </>
        )}
      </Card>
    </div>
  );
}
