// [grouping] Group / device override of the alert grouping (Inherit / On / Off and an own value for
// N, W, A each), with the effective value and where it is inherited from; and the card of the
// device / group page. Built on the shared inherited-override control (InheritedOverride.tsx).
import { useId, useState, type ReactNode } from 'react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import type { EffectiveAlertGrouping, NoiseMode, NoiseResolved } from '../../api/types';
import { decidedHere, type OverrideLevel } from '../../lib/inherited';
import { secondsText } from '../../lib/grouping';
import {
  GROUPING_KEYS,
  GROUPING_RANGE,
  groupingDecidedByOverride,
  groupingFormErrors,
  type GroupingForm,
  type GroupingKey,
  type GroupingValueKey,
} from '../../lib/groupingOverride';
import {
  OverrideCard,
  OverrideFieldset,
  OverrideModeSelect,
  OverrideNumberInput,
  inheritPlaceholder,
  isolate,
  type OverrideCardRow,
} from '../InheritedOverride';
import { Button, Card, Field, Notice } from '../ui';

type GroupingLevel = Exclude<OverrideLevel, 'sensor'>;

/** "On" / "Off" / "3" / "30 s" / "no wait" / "24 hours" / "no limit" */
export function groupingValueText(t: TFunction, key: GroupingKey, value: boolean | number): string {
  switch (key) {
    case 'grouping':
      return t(value ? 'groupingOv.value.on' : 'groupingOv.value.off');
    case 'min_sensors':
      return String(value);
    case 'window_s':
      return Number(value) === 0 ? t('groupingOv.noWait') : secondsText(t, Number(value));
    case 'join_max_age_h':
      return Number(value) === 0
        ? t('groupingOv.noLimit')
        : t('groupingOv.hours', { count: Number(value) });
  }
}

/**
 * The hint under a field: "set here (3)" when this level decides, else "inherited from “Lab” (3)"
 * / "inherited from Settings (3)".
 */
export function groupingSourceHint(
  t: TFunction,
  eff: EffectiveAlertGrouping | null | undefined,
  key: GroupingKey,
  level: GroupingLevel,
  selfId?: number,
): string | undefined {
  if (!eff) return undefined;
  const r = eff[key] as NoiseResolved<boolean | number>;
  const value = groupingValueText(t, key, r.value);
  if (decidedHere(r, level, selfId)) return t('groupingOv.own', { value });
  if (r.source === 'global') return t('groupingOv.inheritedGlobal', { value });
  return t('groupingOv.inherited', {
    source: isolate(r.source_name ?? `#${r.source_id}`),
    value,
  });
}

const VALUE_KEYS: GroupingValueKey[] = ['min_sensors', 'window_s', 'join_max_age_h'];

/**
 * The editor of the group / device forms. `effective` is what applies to the SAVED item: the
 * hints say what "Inherit" gives now and where it comes from. `readOnly` shows the same fields
 * disabled (never offered to viewers: their forms are not opened).
 */
export function GroupingOverrideFields({
  value,
  onChange,
  level,
  effective,
  selfId,
  testId = 'grouping-override',
}: {
  value: GroupingForm;
  onChange: (f: GroupingForm) => void;
  level: GroupingLevel;
  effective?: EffectiveAlertGrouping | null;
  selfId?: number;
  testId?: string;
}) {
  const { t } = useTranslation();
  const err = groupingFormErrors(value);
  const hint = (k: GroupingKey): ReactNode => groupingSourceHint(t, effective, k, level, selfId);
  const placeholder = (k: GroupingValueKey) => {
    const r = effective?.[k];
    return inheritPlaceholder(t, r, level, selfId, r ? groupingValueText(t, k, r.value) : '');
  };
  const tooFew = level === 'device' && effective?.too_few_sensors;
  return (
    <OverrideFieldset
      title={t('groupingOv.title')}
      intro={t(`groupingOv.intro.${level}`)}
      testId={testId}
      after={
        tooFew ? (
          <p className="mb-0 mt-3 text-xs text-ink-muted" data-testid={`${testId}-too-few`}>
            {t('groupingOv.status.tooFew', { n: effective?.min_sensors.value })}
          </p>
        ) : undefined
      }
    >
      <Field
        label={t('groupingOv.key.grouping')}
        hint={hint('grouping')}
        help="help.groupingOverride.grouping"
      >
        <OverrideModeSelect
          testId={`${testId}-mode`}
          value={value.grouping}
          onChange={(v) => onChange({ ...value, grouping: v as NoiseMode })}
        />
      </Field>
      {VALUE_KEYS.map((k) => (
        <Field
          key={k}
          label={t(`groupingOv.field.${k}`)}
          help={`help.groupingOverride.${k}`}
          hint={
            err[k] ? <span className="text-status-down">{t(`groupingOv.err.${k}`)}</span> : hint(k)
          }
        >
          <OverrideNumberInput
            testId={`${testId}-${k.replace(/_/g, '-')}`}
            value={value[k]}
            onChange={(v) => onChange({ ...value, [k]: v })}
            min={GROUPING_RANGE[k].min}
            max={GROUPING_RANGE[k].max}
            placeholder={placeholder(k)}
            invalid={err[k]}
          />
        </Field>
      ))}
    </OverrideFieldset>
  );
}

/**
 * Where the values of a device that overrides nothing come from: the groups in key order without
 * repeats, then the global setting ("inherited from group “Lab” and Notifications › Grouping").
 */
export function groupingInheritedFrom(t: TFunction, eff: EffectiveAlertGrouping): string {
  const seen = new Set<string>();
  const parts: string[] = [];
  let global = false;
  for (const k of GROUPING_KEYS) {
    const r = eff[k] as NoiseResolved<boolean | number>;
    if (r.source === 'global') {
      global = true;
      continue;
    }
    const id = `${r.source}:${r.source_id}`;
    if (seen.has(id)) continue;
    seen.add(id);
    parts.push(
      t(`groupingOv.summary.${r.source === 'group' ? 'group' : 'device'}`, {
        name: isolate(r.source_name ?? `#${r.source_id}`),
      }),
    );
  }
  if (global) parts.push(t('groupingOv.summary.settings'));
  const sources =
    parts.length > 1
      ? t('groupingOv.summary.and', {
          a: parts.slice(0, -1).join(', '),
          b: parts[parts.length - 1],
        })
      : (parts[0] ?? '');
  return t('groupingOv.summary.inherited', { sources });
}

/** True when the device itself sets one of the four keys (its form has an own value). */
export function groupingOverriddenHere(
  eff: EffectiveAlertGrouping,
  level: GroupingLevel,
  selfId?: number,
): boolean {
  return GROUPING_KEYS.some((k) => decidedHere(eff[k], level, selfId));
}

/**
 * Device page: what applies (always: it says whether the device is grouped and what it costs);
 * group page: only when the group or a parent group decides something. A device that overrides
 * nothing (everything inherited) starts collapsed to one line, the state and where it is
 * inherited from, with a control that shows every row; nothing about it is stored.
 */
export function GroupingCard({
  effective,
  level,
  selfId,
  onEdit,
}: {
  effective?: EffectiveAlertGrouping | null;
  level: GroupingLevel;
  selfId?: number;
  onEdit?: () => void;
}) {
  const { t } = useTranslation();
  const [expanded, setExpanded] = useState(false);
  const bodyId = useId();
  if (!effective) return null;
  const decided = groupingDecidedByOverride(effective);
  const collapsible = level === 'device' && !groupingOverriddenHere(effective, level, selfId);
  if (level === 'group' && !decided.length) return null;
  const rows: OverrideCardRow[] = GROUPING_KEYS.map((k) => {
    const r = effective[k] as NoiseResolved<boolean | number>;
    return {
      key: k,
      label: t(`groupingOv.key.${k}`),
      value: groupingValueText(t, k, r.value),
      resolved: r,
      off: r.value === false,
    };
  });
  const status =
    level === 'group'
      ? effective.grouping.value
        ? t('groupingOv.status.groupOn')
        : t('groupingOv.status.groupOff')
      : effective.effective
        ? t('groupingOv.status.on')
        : effective.too_few_sensors && effective.grouping.value
          ? t('groupingOv.status.tooFew', { n: effective.min_sensors.value })
          : t('groupingOv.status.off');
  const toggle = collapsible && (
    <Button
      size="sm"
      variant="ghost"
      onClick={() => setExpanded((x) => !x)}
      aria-expanded={expanded}
      aria-controls={bodyId}
      data-testid="grouping-card-expand"
    >
      {t(expanded ? 'groupingOv.summary.hide' : 'groupingOv.summary.show')}
    </Button>
  );
  if (collapsible && !expanded) {
    return (
      <Card
        title={t('groupingOv.cardTitle')}
        actions={
          onEdit && (
            <Button size="sm" onClick={onEdit} data-testid="grouping-card-edit">
              {t('noiseOv.edit')}
            </Button>
          )
        }
      >
        <div
          className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5"
          data-testid="grouping-card"
          data-collapsed="true"
          id={bodyId}
        >
          <p className="m-0 min-w-0 text-[14px]" data-testid="grouping-card-summary">
            <span data-testid="grouping-card-status" data-effective={String(effective.effective)}>
              {status}
            </span>
            <span className="text-ink-muted">
              {' · '}
              <bdi>{groupingInheritedFrom(t, effective)}</bdi>
            </span>
          </p>
          {toggle}
        </div>
      </Card>
    );
  }
  return (
    <OverrideCard
      title={t('groupingOv.cardTitle')}
      rows={rows}
      level={level}
      selfId={selfId}
      hint={t('groupingOv.cardHint')}
      onEdit={onEdit}
      testId="grouping-card"
      editTestId="grouping-card-edit"
      bodyId={collapsible ? bodyId : undefined}
      footer={toggle || undefined}
    >
      <Notice
        tone={level === 'device' ? (effective.effective ? 'info' : 'neutral') : 'neutral'}
        className="text-[13.5px]"
      >
        <span data-testid="grouping-card-status" data-effective={String(effective.effective)}>
          {status}
        </span>
        {level === 'device' && effective.effective && effective.window_s.value > 0 && (
          <span className="mt-1 block text-xs text-ink-muted">
            {t('groupingOv.windowCost', { w: secondsText(t, effective.window_s.value) })}
          </span>
        )}
      </Notice>
    </OverrideCard>
  );
}
