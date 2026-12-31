// [dash-D1] [teams-T] Settings › Features: the section "Dashboards, cloud and server collectors" with one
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
import { Card, ConfirmDialog, cx, ErrorBox } from '../../ui';
import { useToast } from '../../toast';
import { InfraLimits } from './InfraLimits';
import { SectionBoundary } from '../../SectionBoundary';
import { InfraProtections, INFRA_PROTECTIONS_ANCHOR } from './InfraProtections';
import { useInfraInUse } from '../../../hooks/infraFeatures';
import { INFRA_AREAS } from '../../../api/infra';

export function InfraFeatureSection({ settings }: { settings: Settings }) {
  const ti = useInfraT();
  const { t } = useTranslation();
  const f = infraFeaturesFromSettings(settings);
  const save = useSaveSettings({ toast: false });
  const toast = useToast();
  const [pending, setPending] = useState<InfraFeatureName | null>(null);
  const [errors, setErrors] = useState<Partial<Record<InfraFeatureName, unknown>>>({});
  const ref = useRef<HTMLDivElement>(null);
  const { hash } = useLocation();
  // [1.11 stage D] no area toggle any more: protections and limits show while infrastructure is in use
  // (an older server still answers its area keys: one of them ON counts as in use)
  const legacyArea = INFRA_AREAS.some(
    (a) => (settings as unknown as Record<string, unknown>)[`feature_${a}_enabled`] === true,
  );
  const inUse = useInfraInUse().on || legacyArea;

  // the feature-off page links here (`#infra-features`)
  useEffect(() => {
    if (hash === `#${INFRA_FEATURES_ANCHOR}`) ref.current?.scrollIntoView?.({ block: 'start' });
    if (hash === `#${INFRA_PROTECTIONS_ANCHOR}`)
      document.getElementById(INFRA_PROTECTIONS_ANCHOR)?.scrollIntoView?.({ block: 'start' });
  }, [hash]);

  // [infra-S6] the raw stored value (a dependent toggle can be stored ON while its parent is OFF)
  const stored = (n: InfraFeatureName) =>
    (settings as unknown as Record<string, unknown>)[infraSettingKey(n)] === true;
  // turning a parent OFF while a dependent one is stored ON asks first (it resumes with the parent)
  const [confirmOff, setConfirmOff] = useState<InfraFeatureName | null>(null);
  const dependentsOn = (n: InfraFeatureName) =>
    (Object.entries(INFRA_FEATURE_PARENT) as [InfraFeatureName, InfraFeatureName][])
      .filter(([child, parent]) => parent === n && stored(child))
      .map(([child]) => child);

  const toggle = (name: InfraFeatureName, v: boolean) => {
    if (!v && confirmOff !== name && dependentsOn(name).length) {
      setConfirmOff(name);
      return;
    }
    setConfirmOff(null);
    const resuming = v ? [] : dependentsOn(name);
    setPending(name);
    setErrors((e) => ({ ...e, [name]: null }));
    save.mutate({ [infraSettingKey(name)]: v } as unknown as SettingsInput, {
      onError: (e) => setErrors((x) => ({ ...x, [name]: e })),
      // [infra-S6] said again after the save, from the saved values (no server notice)
      onSuccess: () => {
        if (resuming.length)
          toast.push(
            'info',
            ti('features.offResume', {
              name: ti(`features.name.${name}`),
              list: resuming.map((c) => ti(`features.name.${c}`)).join(', '),
            }),
          );
      },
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
                    <p
                      className="text-xs text-ink-subtle"
                      data-testid="feature-needs"
                      data-inactive={stored(n)}
                    >
                      {/* [1.11 stage E] a collector's parent is a switch, not a monitoring area */}
                      {ti(
                        `features.${stored(n) ? 'inactive' : 'needs'}${parent === 'server_collectors' ? 'Switch' : ''}`,
                        { name: ti(`features.name.${parent}`) },
                      )}
                    </p>
                  )}
                  {!!errors[n] && <ErrorBox error={errors[n]} className="mt-1" />}
                </div>
              </li>
            );
          })}
        </ul>
        <ConfirmDialog
          open={confirmOff !== null}
          title={ti('features.offTitle', {
            name: confirmOff ? ti(`features.name.${confirmOff}`) : '',
          })}
          message={
            confirmOff
              ? ti('features.offResume', {
                  name: ti(`features.name.${confirmOff}`),
                  list: dependentsOn(confirmOff)
                    .map((c) => ti(`features.name.${c}`))
                    .join(', '),
                })
              : ''
          }
          confirmLabel={ti('features.offDo')}
          onConfirm={() => confirmOff && toggle(confirmOff, false)}
          onClose={() => setConfirmOff(null)}
          busy={pending === confirmOff}
        />
        {/* [infra-F0] IT-X4: shown while any infra_* area toggle is ON; [1.11 stage D] while
            infrastructure is in use (a network-only installation shows the card as before) */}
        {inUse && (
          <>
            <SectionBoundary name="infra-protections">
              <InfraProtections />
            </SectionBoundary>
            {/* IT-X7: collapsed, admins (this page is admin-only) */}
            <SectionBoundary name="infra-limits">
              <InfraLimits settings={settings} />
            </SectionBoundary>
          </>
        )}
      </Card>
    </div>
  );
}
