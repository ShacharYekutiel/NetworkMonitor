// [grouping] Settings → Alerts → "Alert grouping" (release 1.8.0): the global on / off (ON by
// default), N, W (0 = no wait, with its cost), A, the default mode and the held-events switch.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import { GROUPING_MODES, type GroupingMode, type Settings } from '../../api/types';
import { parseOverrideInt } from '../../lib/inherited';
import { GROUPING_RANGE } from '../../lib/groupingOverride';
import { cardAnchor } from '../../lib/settingsIndex';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';

import { Button, Card, Checkbox, ErrorBox, Field, Input, Notice, SegmentedControl } from '../ui';
import { LabelWithHelp, useHelpFieldId } from '../HelpTip';
import { rangeProps } from '../../lib/settingsRanges';

type Form = {
  enabled: boolean;
  min: string;
  window: string;
  age: string;
  mode: GroupingMode;
  holdEvents: boolean;
};

/** The settings as stored (the code defaults when a key is absent: ON, 3, 30 s, 24 h, wait, ON). */
export function groupingSettingsForm(s: Settings): Form {
  return {
    enabled: s.alert_grouping_enabled ?? true,
    min: String(s.alert_grouping_min_sensors ?? 3),
    window: String(s.alert_grouping_window_s ?? 30),
    age: String(s.alert_grouping_join_max_age_h ?? 24),
    mode: s.alert_grouping_mode ?? 'wait',
    holdEvents: s.alert_hold_events_enabled ?? true,
  };
}

/** Required values (no "inherit" at the global level). */
export function groupingSettingsErrors(f: Form): { min: boolean; window: boolean; age: boolean } {
  const bad = (v: string, k: keyof typeof GROUPING_RANGE) => {
    const n = parseOverrideInt(v, GROUPING_RANGE[k].min, GROUPING_RANGE[k].max);
    return n === null || n === 'invalid';
  };
  return {
    min: bad(f.min, 'min_sensors'),
    window: bad(f.window, 'window_s'),
    age: bad(f.age, 'join_max_age_h'),
  };
}

function Err({ on, text, hint }: { on: boolean; text: string; hint?: string }) {
  return on ? <span className="text-status-down">{text}</span> : <>{hint}</>;
}

export function AlertGroupingCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const { form, save, submit } = useSettingsForm(settings, groupingSettingsForm);
  const f = form.values;
  const setF = form.setValues;
  const e = groupingSettingsErrors(f);
  const invalid = e.min || e.window || e.age;
  const set = (patch: Partial<Form>) => setF((x) => ({ ...x, ...patch }));
  const modeId = useHelpFieldId();
  return (
    <Card title={t('groupingSettings.title')} anchor={cardAnchor('alertGrouping')}>
      <form
        className="space-y-4"
        data-testid="alert-grouping-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (invalid) return;
          submit((v) => ({
            alert_grouping_enabled: v.enabled,
            alert_grouping_min_sensors: Number(v.min),
            alert_grouping_window_s: Number(v.window),
            alert_grouping_join_max_age_h: Number(v.age),
            alert_grouping_mode: v.mode,
            alert_hold_events_enabled: v.holdEvents,
          }));
        }}
      >
        <ServerChangeNotice form={form} />
        <div data-testid="alert-grouping-upgrade-notice">
          <Notice className="text-[13.5px]">{t('groupingSettings.upgradeNotice')}</Notice>
        </div>
        <p className="m-0 text-xs text-ink-muted">{t('groupingSettings.intro')}</p>
        <div className="space-y-2 rounded-lg border border-line px-4 py-3.5">
          <span data-testid="alert-grouping-enabled">
            <Checkbox
              label={t('groupingSettings.switch')}
              checked={f.enabled}
              onChange={(v) => set({ enabled: v })}
              help="help.settings.alert_grouping_enabled"
            />
          </span>
          <p className="ms-6 text-xs text-ink-muted">{t('groupingSettings.switchHint')}</p>
          <div className="grid grid-cols-1 gap-3 pt-1 sm:grid-cols-3">
            <Field
              label={t('groupingSettings.minSensors')}
              help="help.settings.alert_grouping_min_sensors"
              hint={
                <Err
                  on={e.min}
                  text={t('groupingSettings.minErr')}
                  hint={t('groupingSettings.minHint')}
                />
              }
            >
              <Input
                type="number"
                {...rangeProps('alert_grouping_min_sensors')}
                value={f.min}
                onChange={(x) => set({ min: x.target.value })}
                dir="ltr"
                className="max-w-[8rem]"
                aria-invalid={e.min || undefined}
                data-testid="alert-grouping-min-sensors"
              />
            </Field>
            <Field
              label={t('groupingSettings.window')}
              help="help.settings.alert_grouping_window_s"
              hint={
                <Err
                  on={e.window}
                  text={t('groupingSettings.windowErr')}
                  hint={
                    f.window.trim() === '0'
                      ? t('groupingSettings.windowZero')
                      : t('groupingSettings.windowHelp')
                  }
                />
              }
            >
              <Input
                type="number"
                {...rangeProps('alert_grouping_window_s')}
                value={f.window}
                onChange={(x) => set({ window: x.target.value })}
                dir="ltr"
                className="max-w-[8rem]"
                aria-invalid={e.window || undefined}
                data-testid="alert-grouping-window"
              />
            </Field>
            <Field
              label={t('groupingSettings.joinMaxAge')}
              help="help.settings.alert_grouping_join_max_age_h"
              hint={
                <Err
                  on={e.age}
                  text={t('groupingSettings.joinErr')}
                  hint={t('groupingSettings.joinHint')}
                />
              }
            >
              <Input
                type="number"
                {...rangeProps('alert_grouping_join_max_age_h')}
                value={f.age}
                onChange={(x) => set({ age: x.target.value })}
                dir="ltr"
                className="max-w-[8rem]"
                aria-invalid={e.age || undefined}
                data-testid="alert-grouping-join-max-age"
              />
            </Field>
          </div>
          <div className="space-y-1.5 pt-1" data-testid="alert-grouping-mode">
            <LabelWithHelp
              helpKey="help.settings.alert_grouping_mode"
              fieldId={modeId}
              className="flex items-center gap-1"
            >
              <span className="block text-[13px] font-medium text-ink-muted">
                {t('groupingSettings.mode')}
              </span>
            </LabelWithHelp>
            <SegmentedControl
              id={modeId}
              size="sm"
              label={t('groupingSettings.mode')}
              value={f.mode}
              onChange={(v) => set({ mode: v })}
              options={GROUPING_MODES.map((m) => ({
                value: m,
                label: t(`groupingSettings.modeValue.${m}`),
              }))}
            />
            <p className="m-0 text-xs text-ink-muted">
              {t(`groupingSettings.modeHint.${f.mode}`)} {t('groupingSettings.modeRules')}
            </p>
          </div>
        </div>
        <div className="space-y-1 rounded-lg border border-line px-4 py-3.5">
          <span data-testid="alert-hold-events">
            <Checkbox
              label={t('groupingSettings.holdEvents')}
              checked={f.holdEvents}
              onChange={(v) => set({ holdEvents: v })}
              help="help.settings.alert_hold_events_enabled"
            />
          </span>
          <p className="ms-6 text-xs text-ink-muted">{t('groupingSettings.holdEventsHint')}</p>
        </div>
        <p className="m-0 text-xs text-ink-muted">
          {t('groupingSettings.overridesHint')}{' '}
          <Link to="/device-incidents" className="font-medium text-accent-ink hover:underline">
            {t('di.title')}
          </Link>
        </p>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button
            type="submit"
            variant="primary"
            busy={save.isPending}
            disabled={invalid}
            data-testid="alert-grouping-save"
          >
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}
