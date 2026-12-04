// [infra-S5] A setting-backed channel bound (data-model § Schema 2 "Setting-backed bound"; owner
// items 19-21): the channel carries `effective_thresholds` — per bound the value in force at the last
// evaluation and where it came from: this sensor's own override, the binding's parameter, or a
// setting (linked to its row in Settings › Features › limits for admins). Nothing is rendered for a
// channel without the key, so every other sensor looks as before. The sensor's own field stays
// editable: a value saved there becomes the source "sensor".
import { Link } from 'react-router';
import type { Channel } from '../../../api/types';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { limitAnchor } from '../settings/InfraLimits';

export type Bound = 'warning_min' | 'warning_max' | 'down_min' | 'down_max';
export type EffectiveThreshold = {
  value: number | null;
  source: 'sensor' | 'param' | 'setting';
  setting: string;
  param: string | null;
};
/** [infra-S6] B7 83e1217: a `status_from` channel's status choice (items 26 / 27); "off" = shown, never drives the status */
export type EffectiveStatus = {
  value: 'warning' | 'down' | 'off';
  source: 'setting';
  setting: string;
  param: null;
};
/** `Channel.effective_thresholds` (absent on every channel without a setting-backed bound). */
export type ChannelWithBounds = Channel & {
  effective_thresholds?: Partial<Record<Bound, EffectiveThreshold>> & { status?: EffectiveStatus };
};

export function effectiveStatusOf(c: Channel): EffectiveStatus | null {
  const s = (c as ChannelWithBounds).effective_thresholds?.status;
  return s && typeof s === 'object' && ['warning', 'down', 'off'].includes(s.value) ? s : null;
}

function SettingName({ setting }: { setting: string }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const name = ti(`limits.name.${setting}`, { defaultValue: setting });
  return isAdmin ? (
    <Link
      to={`/settings?tab=features#${limitAnchor(setting)}`}
      className="text-accent-ink underline underline-offset-2"
    >
      {name}
    </Link>
  ) : (
    <span className="font-medium">{name}</span>
  );
}

/**
 * "Status: from setting <name> (warning)" of a `status_from` channel. ThresholdEditor (shared, not
 * changed again) renders EffectiveBound once per bound; the status line goes with the first bound it
 * renders (`warning_max`), so it appears once per channel.
 */
function EffectiveStatusLine({ channel }: { channel: Channel }) {
  const ti = useInfraT();
  const st = effectiveStatusOf(channel);
  if (!st) return null;
  return (
    <span
      className="mt-1 block text-xs text-ink-muted"
      data-testid="effective-status"
      data-value={st.value}
    >
      {ti('s6.bound.status')} {ti('s5.bound.fromSetting')} <SettingName setting={st.setting} /> (
      {ti(`s6.bound.statusValue.${st.value}`)})
    </span>
  );
}

export function effectiveOf(c: Channel, bound: Bound): EffectiveThreshold | null {
  return (c as ChannelWithBounds).effective_thresholds?.[bound] ?? null;
}

export function EffectiveBound({ channel, bound }: { channel: Channel; bound: Bound }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const e = effectiveOf(channel, bound);
  const status = bound === 'warning_max' ? <EffectiveStatusLine channel={channel} /> : null;
  if (!e) return status;
  const name = ti(`limits.name.${e.setting}`, { defaultValue: e.setting });
  const value =
    e.value === null
      ? ti('s5.bound.none')
      : `${formatNumber(e.value)}${channel.unit ? ` ${channel.unit}` : ''}`;
  return (
    <>
      <span
        className="mt-1 block text-xs text-ink-muted"
        data-testid="effective-bound"
        data-bound={bound}
        data-source={e.source}
      >
        {ti('s5.bound.effective')} <bdi dir="ltr">{value}</bdi> ·{' '}
        {e.source === 'setting' ? (
          <>
            {ti('s5.bound.fromSetting')}{' '}
            {isAdmin ? (
              <Link
                to={`/settings?tab=features#${limitAnchor(e.setting)}`}
                className="text-accent-ink underline underline-offset-2"
              >
                {name}
              </Link>
            ) : (
              <span className="font-medium">{name}</span>
            )}
          </>
        ) : e.source === 'param' ? (
          ti('s5.bound.fromParam')
        ) : (
          ti('s5.bound.fromSensor')
        )}
      </span>
      {status}
    </>
  );
}
