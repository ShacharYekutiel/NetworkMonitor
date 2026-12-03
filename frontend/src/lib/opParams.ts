// [ops] The operation detail's parameters as words: the enum-like values of a kind's `params`
// (docs/api.md § [ops] Kinds) get the labels their own screens use, in the UI language; names and
// other free text are shown as they are; an unknown value falls back to the raw value. Pure.
import type { TFunction } from 'i18next';
import type { Operation } from '../api/operations';
import type { DeviceTemplate } from '../api/types';
import { auditActionTitle } from './audit';
import { formatDateTime, formatNumber } from './format';
import { templateName } from './templates';

export interface ParamContext {
  /** GET /api/device-templates (for `template_id`); undefined while loading → the raw id. */
  templates?: DeviceTemplate[];
  lang: string;
}

/** `t(key)`, or the raw value when the key does not exist (a newer server's value). */
function label(t: TFunction, key: string, raw: string): string {
  return t(key, { defaultValue: raw });
}

/** ISO timestamps as the app's date-time; anything else as it is. */
function dateValue(v: string): string {
  if (!/^\d{4}-\d{2}-\d{2}T/.test(v)) return v;
  const s = formatDateTime(v);
  return s === '—' ? v : s;
}

const DATE_KEYS = new Set(['period_start', 'period_end', 'until', 'since']);

/** The shown value of one parameter of `op` (never empty: missing → "—"). */
export function paramValue(
  t: TFunction,
  op: Pick<Operation, 'kind' | 'params'>,
  key: string,
  v: unknown,
  ctx: ParamContext,
): string {
  const p = op.params;
  // null means something per key: the mapping's severity, the inherited noise setting
  if (v === null || v === undefined) {
    if (key === 'severity_down' || key === 'severity_warning') return t('severity.automatic');
    if (
      op.kind === 'sensors.bulk_event_noise' &&
      (key === 'debounce_polls' || key === 'debounce_min_s')
    )
      return t('noiseOv.mode.inherit');
    return '—';
  }
  if (typeof v === 'boolean') return v ? t('opsHistory.yes') : t('opsHistory.no');
  if (typeof v === 'number') return formatNumber(v, 0);
  const s = String(v);
  switch (key) {
    case 'template_id':
      // the template's display name (any vendor), as the apply dialog shows it
      return templateName(ctx.templates, s, ctx.lang);
    case 'interfaces':
      return label(t, `applyPorts.choice.${s}`, s);
    case 'impact':
      return label(t, `impact.option.${s}`, s);
    case 'severity_down':
    case 'severity_warning':
      return label(t, `severity.level.${s}`, s);
    case 'debounce':
    case 'flap':
      return label(t, `noiseOv.mode.${s}`, s);
    case 'type':
      if (op.kind !== 'sensors.create_many') return s;
      return s === 'mixed' ? t('opsHistory.value.mixedTypes') : label(t, `sensorType.${s}`, s);
    case 'action':
      if (op.kind === 'alert_rule.existing_problems') {
        if (s === 'summary') return t('existing.optSummary');
        if (s === 'notify') return t('existing.optNotify');
        return s;
      }
      if (op.kind === 'syslog.cleanup') {
        if (s === 'drop') return t('syslogFilters.action.drop');
        if (s === 'keep')
          return typeof p.keep_n === 'number'
            ? t('syslogFilters.action.keepN', { n: p.keep_n })
            : t('syslogFilters.action.keepLong');
        return s;
      }
      if (op.kind === 'export.audit_csv') return auditActionTitle(t, s);
      return s;
    case 'entity_type':
      return op.kind === 'export.audit_csv' ? label(t, `audit.entityType.${s}`, s) : s;
    case 'source':
      if (op.kind !== 'export.assistant_table') return s;
      if (s === 'data') return t('assistant.export.fullData');
      if (s === 'shown') return t('assistant.export.asShown');
      return s;
    case 'format':
      return op.kind === 'export.assistant_table' ? label(t, `assistant.export.fmt.${s}`, s) : s;
    default:
      return DATE_KEYS.has(key) ? dateValue(s) : s;
  }
}
