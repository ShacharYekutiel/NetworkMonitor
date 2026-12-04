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
/** `Channel.effective_thresholds` (absent on every channel without a setting-backed bound). */
export type ChannelWithBounds = Channel & {
  effective_thresholds?: Partial<Record<Bound, EffectiveThreshold>>;
};

export function effectiveOf(c: Channel, bound: Bound): EffectiveThreshold | null {
  return (c as ChannelWithBounds).effective_thresholds?.[bound] ?? null;
}

export function EffectiveBound({ channel, bound }: { channel: Channel; bound: Bound }) {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const e = effectiveOf(channel, bound);
  if (!e) return null;
  const name = ti(`limits.name.${e.setting}`, { defaultValue: e.setting });
  const value =
    e.value === null
      ? ti('s5.bound.none')
      : `${formatNumber(e.value)}${channel.unit ? ` ${channel.unit}` : ''}`;
  return (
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
  );
}
