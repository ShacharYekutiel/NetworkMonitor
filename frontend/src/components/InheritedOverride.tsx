// The inherit / on / off + own value override control of the sensor / device / group forms and
// the card that shows what applies and where it comes from. One look and interaction for every
// inherited setting: the 1.7.0 event-log noise protection (noise/NoiseOverride.tsx) and the
// 1.8.0 alert grouping (grouping/GroupingOverride.tsx).
import type { ReactNode } from 'react';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { NOISE_MODES, type NoiseResolved } from '../api/types';
import { decidedHere, type OverrideLevel } from '../lib/inherited';
import { Button, Card, Input, Select, TAG, TAG_TONE, cx } from './ui';

/** isolated (FSI … PDI): a Latin name inside Hebrew quotes keeps the quotes in place */
export function isolate(name: string): string {
  return `⁨${name}⁩`;
}

/** "set on this sensor" / "from device “sw-1”" / "global setting" */
export function sourceText(
  t: TFunction,
  r: NoiseResolved<unknown>,
  self: OverrideLevel,
  selfId?: number,
): string {
  if (r.source === 'global') return t('noiseOv.source.global');
  if (r.source === self && (selfId === undefined || r.source_id === selfId))
    return t(`noiseOv.source.self.${self}`);
  const name = isolate(r.source_name ?? `#${r.source_id}`);
  return t(`noiseOv.source.${r.source}`, { name });
}

export type KeepMode = (typeof NOISE_MODES)[number] | 'keep';

/** Inherit / On / Off (and "Leave unchanged" in bulk dialogs). */
export function OverrideModeSelect({
  value,
  onChange,
  testId,
  keep,
  labels,
  ariaLabel,
  id,
}: {
  value: KeepMode;
  onChange: (v: KeepMode) => void;
  testId?: string;
  keep?: boolean;
  /** i18n keys per mode (default "noiseOv.mode.*") */
  labels?: Partial<Record<KeepMode, string>>;
  ariaLabel?: string;
  /** [help] set by <Field help> while the help is on */
  id?: string;
}) {
  const { t } = useTranslation();
  return (
    <Select
      id={id}
      value={value}
      data-testid={testId}
      aria-label={ariaLabel}
      onChange={(e) => onChange(e.target.value as KeepMode)}
    >
      {keep && <option value="keep">{t('noiseOv.bulk.leave')}</option>}
      {NOISE_MODES.map((m) => (
        <option key={m} value={m}>
          {t(labels?.[m] ?? `noiseOv.mode.${m}`)}
        </option>
      ))}
    </Select>
  );
}

/** The bordered group of the override fields inside a form. */
export function OverrideFieldset({
  title,
  intro,
  testId,
  children,
  after,
}: {
  title: ReactNode;
  intro?: ReactNode;
  testId: string;
  children: ReactNode;
  /** a line under the fields (spans the grid) */
  after?: ReactNode;
}) {
  return (
    <fieldset className="rounded-lg border border-line px-4 py-3.5" data-testid={testId}>
      <legend className="px-1 text-xs font-semibold text-ink-muted">{title}</legend>
      {intro && <p className="mb-3 mt-0 text-xs text-ink-muted">{intro}</p>}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">{children}</div>
      {after}
    </fieldset>
  );
}

/** A number field of an override: empty = inherit, the placeholder shows the inherited value. */
export function OverrideNumberInput({
  value,
  onChange,
  min,
  max,
  placeholder,
  testId,
  ariaLabel,
  invalid,
  id,
}: {
  value: string;
  onChange: (v: string) => void;
  min: number;
  max: number;
  placeholder: string;
  testId?: string;
  ariaLabel?: string;
  invalid?: boolean;
  /** [help] set by <Field help> while the help is on */
  id?: string;
}) {
  return (
    <Input
      id={id}
      type="number"
      min={min}
      max={max}
      dir="ltr"
      data-testid={testId}
      aria-label={ariaLabel}
      aria-invalid={invalid || undefined}
      value={value}
      placeholder={placeholder}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

/**
 * The placeholder of a value field: "Inherit (3)" while this level does not decide the value,
 * plain "Inherit" when it does (the field then holds the own value).
 */
export function inheritPlaceholder(
  t: TFunction,
  r: NoiseResolved<unknown> | undefined,
  level: OverrideLevel,
  selfId: number | undefined,
  valueText: string,
): string {
  if (!r || decidedHere(r, level, selfId)) return t('noiseOv.mode.inherit');
  return t('noiseOv.inheritValue', { value: valueText });
}

export type OverrideCardRow = {
  key: string;
  label: string;
  value: string;
  resolved: NoiseResolved<unknown>;
  /** the value is an "off" (warning tone when an override decides it) */
  off?: boolean;
};

/**
 * What applies and where it comes from (sensor / device / group page): one row per key, the
 * value as a tag (accent / warning when some level decides it, neutral for the global setting).
 */
export function OverrideCard({
  title,
  rows,
  level,
  selfId,
  hint,
  onEdit,
  testId,
  rowTestId,
  editTestId,
  bodyId,
  footer,
  children,
}: {
  title: ReactNode;
  rows: OverrideCardRow[];
  level: OverrideLevel;
  selfId?: number;
  hint?: ReactNode;
  onEdit?: () => void;
  testId: string;
  /** rows are `${rowTestId}-${key}` (default: testId) */
  rowTestId?: string;
  editTestId?: string;
  /** id of the body (the target of an expand control's aria-controls) */
  bodyId?: string;
  /** below the hint, e.g. a "Hide details" control */
  footer?: ReactNode;
  children?: ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <Card
      title={title}
      actions={
        onEdit && (
          <Button size="sm" onClick={onEdit} data-testid={editTestId}>
            {t('noiseOv.edit')}
          </Button>
        )
      }
    >
      <div data-testid={testId} className="space-y-2" id={bodyId}>
        {children}
        <dl className="m-0 grid grid-cols-[max-content_minmax(0,1fr)] gap-x-[18px] gap-y-2 text-[14px]">
          {rows.map((row) => {
            const own = row.resolved.source !== 'global';
            return (
              <div
                key={row.key}
                className="contents"
                data-testid={`${rowTestId ?? testId}-${row.key}`}
              >
                <dt className="text-ink-muted">{row.label}</dt>
                <dd className="m-0 min-w-0 text-end">
                  <span
                    className={cx(
                      TAG,
                      own ? (row.off ? TAG_TONE.warning : TAG_TONE.accent) : TAG_TONE.neutral,
                    )}
                  >
                    {row.value}
                  </span>{' '}
                  <span className="text-xs text-ink-muted">
                    <bdi>{sourceText(t, row.resolved, level, selfId)}</bdi>
                  </span>
                </dd>
              </div>
            );
          })}
        </dl>
        {hint && <p className="m-0 text-xs text-ink-subtle">{hint}</p>}
        {footer && <div className="flex justify-end">{footer}</div>}
      </div>
    </Card>
  );
}
