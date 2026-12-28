// [if-noise] Settings → General: "Sensor event noise" (debounce + flapping, both ON by default)
// and "Important ports" (which port properties count; the pre-upgrade meaning is a choice).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import {
  IMPORTANT_CRITERIA,
  type ImportantCriterion,
  type Settings,
  type SettingsInput,
} from '../../api/types';
import { AUTO_SENSOR_KEY } from '../../lib/portSensor';
import { cardAnchor } from '../../lib/settingsIndex';
import {
  holdSeconds,
  legacyCriteria,
  noiseFormErrors,
  normalizeCriteria,
  type NoiseForm,
} from '../../lib/noise';
import { useSettingsForm } from '../features/common';
import { ServerChangeNotice } from '../ServerChangeNotice';

import { Button, Card, Checkbox, ErrorBox, Field, Input, Notice } from '../ui';
import { rangeProps } from '../../lib/settingsRanges';

function formFrom(s: Settings): NoiseForm {
  return {
    debounce: s.sensor_event_debounce_enabled ?? true,
    polls: String(s.sensor_event_debounce_polls ?? 1),
    minS: String(s.sensor_event_debounce_min_s ?? 0),
    flap: s.sensor_event_flap_enabled ?? true,
    threshold: String(s.flap_threshold ?? 5),
    windowMin: String(s.flap_window_min ?? 10),
    quietMin: String(s.flap_quiet_min ?? 15),
  };
}

function Err({ on, text, hint }: { on: boolean; text: string; hint?: string }) {
  return on ? <span className="text-status-down">{text}</span> : <>{hint}</>;
}

export function SensorEventNoiseCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const { form, save, submit } = useSettingsForm(settings, formFrom);
  const f = form.values;
  const setF = form.setValues;
  const e = noiseFormErrors(f);
  const invalid = Object.values(e).some(Boolean);
  const set = (patch: Partial<NoiseForm>) => setF((x) => ({ ...x, ...patch }));
  const hold60 = Math.round(holdSeconds(60, Number(f.polls) || 1, Number(f.minS) || 0));
  const confirm60 = Math.max((Number(f.polls) || 1) * 60, Number(f.minS) || 0);
  return (
    <Card title={t('noise.title')} anchor={cardAnchor('sensorNoise')}>
      <form
        className="space-y-4"
        data-testid="sensor-noise-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (invalid) return;
          submit((v) => ({
            sensor_event_debounce_enabled: v.debounce,
            sensor_event_debounce_polls: Number(v.polls),
            sensor_event_debounce_min_s: Number(v.minS),
            sensor_event_flap_enabled: v.flap,
            flap_threshold: Number(v.threshold),
            flap_window_min: Number(v.windowMin),
            flap_quiet_min: Number(v.quietMin),
          }));
        }}
      >
        <ServerChangeNotice form={form} />
        <p className="text-xs text-ink-muted">{t('noise.intro')}</p>
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <div className="space-y-2 rounded-lg border border-line px-4 py-3.5">
            <Checkbox
              label={t('noise.debounce')}
              checked={f.debounce}
              onChange={(v) => set({ debounce: v })}
              help="help.settings.sensor_event_debounce_enabled"
            />
            <p className="text-xs text-ink-muted">{t('noise.debounceHint')}</p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <Field
                label={t('noise.polls')}
                help="help.settings.sensor_event_debounce_polls"
                hint={<Err on={e.polls} text={t('noise.pollsErr')} hint={t('noise.pollsHint')} />}
              >
                <Input
                  type="number"
                  {...rangeProps('sensor_event_debounce_polls')}
                  value={f.polls}
                  disabled={!f.debounce}
                  onChange={(x) => set({ polls: x.target.value })}
                  dir="ltr"
                  className="max-w-[8rem]"
                  data-testid="debounce-polls"
                />
              </Field>
              <Field
                label={t('noise.minS')}
                help="help.settings.sensor_event_debounce_min_s"
                hint={<Err on={e.minS} text={t('noise.minSErr')} hint={t('noise.minSHint')} />}
              >
                <Input
                  type="number"
                  {...rangeProps('sensor_event_debounce_min_s')}
                  value={f.minS}
                  disabled={!f.debounce}
                  onChange={(x) => set({ minS: x.target.value })}
                  dir="ltr"
                  className="max-w-[8rem]"
                  data-testid="debounce-min-s"
                />
              </Field>
            </div>
            {f.debounce && !e.polls && !e.minS && (
              <p className="text-xs text-ink-muted" data-testid="debounce-example">
                {t('noise.example', { s: hold60, c: confirm60 })}
              </p>
            )}
          </div>
          <div className="space-y-2 rounded-lg border border-line px-4 py-3.5">
            <Checkbox
              label={t('noise.flap')}
              checked={f.flap}
              onChange={(v) => set({ flap: v })}
              help="help.settings.sensor_event_flap_enabled"
            />
            <p className="text-xs text-ink-muted">
              {t('noise.flapHint', {
                n: f.threshold || '?',
                w: f.windowMin || '?',
                q: f.quietMin || '?',
              })}
            </p>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
              <Field
                label={t('flapping.threshold')}
                help="help.settings.flap_threshold"
                hint={<Err on={e.threshold} text={t('flapping.thresholdErr')} />}
              >
                <Input
                  type="number"
                  {...rangeProps('flap_threshold')}
                  value={f.threshold}
                  onChange={(x) => set({ threshold: x.target.value })}
                  dir="ltr"
                  data-testid="noise-flap-threshold"
                />
              </Field>
              <Field
                label={t('flapping.window')}
                help="help.settings.flap_window_min"
                hint={<Err on={e.window} text={t('flapping.windowErr')} />}
              >
                <Input
                  type="number"
                  {...rangeProps('flap_window_min')}
                  value={f.windowMin}
                  onChange={(x) => set({ windowMin: x.target.value })}
                  dir="ltr"
                />
              </Field>
              <Field
                label={t('flapping.quiet')}
                help="help.settings.flap_quiet_min"
                hint={<Err on={e.quiet} text={t('flapping.quietErr')} />}
              >
                <Input
                  type="number"
                  {...rangeProps('flap_quiet_min')}
                  value={f.quietMin}
                  onChange={(x) => set({ quietMin: x.target.value })}
                  dir="ltr"
                />
              </Field>
            </div>
            <p className="text-xs text-ink-subtle">{t('noise.sharedHint')}</p>
          </div>
        </div>
        <p className="text-xs text-ink-muted">
          {t('noise.alertsNote')}{' '}
          <Link to="/events?view=noisy" className="font-medium text-accent-ink hover:underline">
            {t('noise.noisyLink')}
          </Link>
        </p>
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={invalid}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}

/** [help] longest port description pattern (the schema's max_length) */
export const IMPORTANT_PATTERN_MAX = 200;

const RE2_UNSUPPORTED = /\\[1-9]|\(\?[=!<]/; // backreferences / lookaround (the server uses RE2)

export function patternError(p: string): boolean {
  const s = p.trim();
  if (!s) return false;
  if (s.length > IMPORTANT_PATTERN_MAX || RE2_UNSUPPORTED.test(s)) return true;
  try {
    new RegExp(s, 'i');
    return false;
  } catch {
    return true;
  }
}

/** [1.8.1] `important_port_auto_sensor` (ON by default; a server without the key: not shown) */
function autoSensorOf(s: Settings): boolean | undefined {
  const v = (s as Settings & { [AUTO_SENSOR_KEY]?: boolean })[AUTO_SENSOR_KEY];
  return typeof v === 'boolean' ? v : undefined;
}

export function ImportantPortsCard({ settings }: { settings: Settings }) {
  const { t } = useTranslation();
  const { form, save, submit } = useSettingsForm(settings, (s) => ({
    crit: (s.important_port_criteria ?? ['uplink', 'lag', 'trunk', 'irf']) as ImportantCriterion[],
    pattern: s.important_port_description_pattern ?? '',
    autoSensor: autoSensorOf(s),
  }));
  const [crit, setCrit] = form.field('crit');
  const [pattern, setPattern] = form.field('pattern');
  const [autoSensor, setAutoSensor] = form.field('autoSensor');
  const bad = patternError(pattern);
  const toggle = (c: ImportantCriterion, on: boolean) =>
    setCrit((x) => normalizeCriteria(on ? [...x, c] : x.filter((y) => y !== c)));
  return (
    <Card title={t('importantPorts.title')} anchor={cardAnchor('importantPorts')}>
      <form
        className="space-y-4"
        data-testid="important-ports-settings"
        onSubmit={(ev) => {
          ev.preventDefault();
          if (!bad)
            submit(
              (v) =>
                ({
                  important_port_criteria: v.crit,
                  important_port_description_pattern: v.pattern.trim(),
                  ...(v.autoSensor === undefined ? {} : { [AUTO_SENSOR_KEY]: v.autoSensor }),
                }) as SettingsInput,
            );
        }}
      >
        <ServerChangeNotice form={form} />
        <p className="text-xs text-ink-muted">{t('importantPorts.intro')}</p>
        {legacyCriteria(settings.important_port_criteria) && (
          <div data-testid="important-legacy-notice">
            <Notice tone="warning" className="text-sm">
              {t('importantPorts.legacyNotice')}
            </Notice>
          </div>
        )}
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          {IMPORTANT_CRITERIA.map((c) => (
            <div key={c} className="space-y-0.5" data-testid={`criterion-${c}`}>
              <Checkbox
                label={t(`importantPorts.criterion.${c}`)}
                checked={crit.includes(c)}
                onChange={(v) => toggle(c, v)}
                help={`help.settings.importantCriterion.${c}`}
              />
              <p className="ms-6 text-xs text-ink-muted">{t(`importantPorts.hint.${c}`)}</p>
            </div>
          ))}
        </div>
        <Field
          label={t('importantPorts.pattern')}
          help="help.settings.important_port_description_pattern"
          hint={
            <Err
              on={bad}
              text={t('importantPorts.patternErr')}
              hint={t('importantPorts.patternHint')}
            />
          }
        >
          <Input
            value={pattern}
            onChange={(x) => setPattern(x.target.value)}
            dir="ltr"
            className="font-mono"
            maxLength={IMPORTANT_PATTERN_MAX}
            placeholder="uplink|core|server"
            data-testid="important-pattern"
          />
        </Field>
        <p className="text-xs text-ink-muted">{t('importantPorts.marksHint')}</p>
        {autoSensor !== undefined && (
          <div
            className="space-y-0.5"
            data-testid="important-auto-sensor"
            data-anchor="important-auto-sensor"
          >
            <Checkbox
              label={t('importantPorts.autoSensor')}
              checked={autoSensor}
              onChange={setAutoSensor}
              help="help.settings.important_port_auto_sensor"
            />
            <p className="ms-6 text-xs text-ink-muted">{t('importantPorts.autoSensorHint')}</p>
          </div>
        )}
        <ErrorBox error={save.error} />
        <div className="flex justify-end">
          <Button type="submit" variant="primary" busy={save.isPending} disabled={bad}>
            {t('common.save')}
          </Button>
        </div>
      </form>
    </Card>
  );
}
