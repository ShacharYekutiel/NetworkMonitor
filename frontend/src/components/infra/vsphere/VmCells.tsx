// [infra-S1] Cells of the VM list shared by the table and the phone cards: power, condition badges
// (status colour **and** glyph **and** text), the "no longer exists" mark, metrics. Names and
// addresses are isolated (`<bdi dir="auto">` / LTR) so they read correctly in Hebrew.
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { InfraObject } from '../../../api/infraVsphere';
import { serverText, useInfraT } from '../../../i18n/infra';
import { formatDateTime, formatNumber, formatValue } from '../../../lib/format';
import { STATUS_SOFT, statusClass } from '../../../lib/status';
import { BanIcon } from '../../icons';
import { StatusGlyph } from '../../Status';
import { cx } from '../../ui';
import { rowConditions, vmIsTemplate, vmPower, vmText } from './vmView';

const DASH = '—';

/** Power state as a word with a small neutral dot (not a status colour: power is not health). */
export function PowerCell({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  const p = vmPower(o);
  return (
    <span
      data-testid="vm-power"
      data-power={p ?? 'unknown'}
      className={cx(
        'inline-flex items-center gap-1.5 whitespace-nowrap',
        p === 'on' ? 'text-ink' : 'text-ink-muted',
      )}
    >
      <span
        aria-hidden
        className={cx(
          'inline-block h-2 w-2 shrink-0 rounded-full',
          p === 'on' ? 'bg-ink' : p === 'suspended' ? 'border border-ink-muted' : 'bg-line-strong',
        )}
      />
      {ti(`s1.power.${p ?? 'unknown'}`)}
    </span>
  );
}

export function conditionName(ti: ReturnType<typeof useInfraT>, id: string): string {
  const k = `s1.cond.${id}`;
  const s = ti(k);
  return s === `infra.${k}` ? id : s;
}

/** One badge per condition currently met; "—" when none. `max` badges, then "+N". */
export function ConditionBadges({ o, max }: { o: InfraObject; max?: number }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const list = rowConditions(o);
  if (!list.length)
    return (
      <span className="text-ink-subtle" title={ti('s1.cond.none')}>
        {DASH}
      </span>
    );
  const shown = max !== undefined ? list.slice(0, max) : list;
  const more = list.length - shown.length;
  return (
    <span className="inline-flex min-w-0 flex-wrap gap-1" data-testid="vm-conditions">
      {shown.map((c) => {
        const name = conditionName(ti, c.id);
        const detail = serverText(c.detail, c.detail_l10n, i18n.language);
        return (
          <span
            key={c.id}
            data-testid="vm-condition"
            data-condition={c.id}
            data-state={c.state}
            title={[name, detail, ti('s1.cond.since', { time: formatDateTime(c.since) })]
              .filter(Boolean)
              .join(' — ')}
            className={cx(
              'inline-flex h-[22px] max-w-full items-center gap-1 overflow-hidden whitespace-nowrap rounded-full pe-2 ps-1.5 text-xs font-semibold',
              statusClass(c.state, STATUS_SOFT),
            )}
          >
            <StatusGlyph status={c.state} />
            <span className="truncate">{name}</span>
          </span>
        );
      })}
      {more > 0 && (
        <span
          className="inline-flex h-[22px] items-center rounded-full bg-chip px-2 text-xs font-semibold text-ink-muted"
          title={list
            .slice(shown.length)
            .map((c) => conditionName(ti, c.id))
            .join(', ')}
        >
          +{more}
        </span>
      )}
    </span>
  );
}

/** "No longer exists" (the object was removed in vCenter): a glyph and the word, never colour alone. */
export function RemovedMark({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  if (!o.deleted_at) return null;
  return (
    <span
      data-testid="vm-removed"
      title={ti('s1.removedTitle', { time: formatDateTime(o.deleted_at) })}
      className="inline-flex h-[20px] shrink-0 items-center gap-1 whitespace-nowrap rounded-full bg-chip pe-2 ps-1.5 text-[11.5px] font-semibold text-ink-muted"
    >
      <BanIcon size={12} strokeWidth={2.5} />
      {ti('s1.removed')}
    </span>
  );
}

export function TemplateMark({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  if (!vmIsTemplate(o)) return null;
  return (
    <span
      data-testid="vm-template"
      className="inline-flex h-[20px] shrink-0 items-center whitespace-nowrap rounded-full bg-chip px-2 text-[11.5px] font-semibold text-ink-muted"
    >
      {ti('s1.template')}
    </span>
  );
}

/** The VM's name (isolated) with its marks. */
export function NameCell({ o }: { o: InfraObject }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <bdi dir="auto" className="min-w-0 truncate font-medium" title={o.name} data-testid="vm-name">
        {o.name}
      </bdi>
      <TemplateMark o={o} />
      <RemovedMark o={o} />
    </span>
  );
}

export function AutoText({ text, ltr }: { text: string | null | undefined; ltr?: boolean }) {
  if (!text) return <span className="text-ink-subtle">{DASH}</span>;
  return (
    <bdi dir={ltr ? 'ltr' : 'auto'} className="block truncate" title={text}>
      {text}
    </bdi>
  );
}

export function HostCell({ o }: { o: InfraObject }) {
  if (!o.host) return <span className="text-ink-subtle">{DASH}</span>;
  const name = (
    <bdi dir="auto" className="truncate" title={o.host.name}>
      {o.host.name}
    </bdi>
  );
  return o.host.device_id ? (
    <Link
      to={`/devices/${o.host.device_id}`}
      className="block truncate text-accent-ink hover:underline"
    >
      {name}
    </Link>
  ) : (
    <span className="block truncate">{name}</span>
  );
}

export function CpuCell({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  const mhz = vmText.cpuMhz(o);
  const n = vmText.cpuCount(o);
  if (mhz === null && n === null) return <span className="text-ink-subtle">{DASH}</span>;
  return (
    <span className="num whitespace-nowrap">
      {mhz !== null && <bdi dir="ltr">{ti('s1.cell.mhz', { value: formatNumber(mhz, 0) })}</bdi>}
      {n !== null && (
        <span className="text-ink-muted">
          {mhz !== null && ' · '}
          {ti('s1.cell.vcpu', { count: n })}
        </span>
      )}
    </span>
  );
}

const mb = (v: number) => formatValue(v * 1024 * 1024, 'B');

export function MemCell({ o }: { o: InfraObject }) {
  const used = vmText.memUsed(o);
  const total = vmText.memTotal(o);
  if (used === null && total === null) return <span className="text-ink-subtle">{DASH}</span>;
  return (
    <bdi dir="ltr" className="num whitespace-nowrap">
      {used !== null ? mb(used) : DASH}
      {total !== null && <span className="text-ink-muted"> / {mb(total)}</span>}
    </bdi>
  );
}

export function ToolsCell({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  const tools = vmText.tools(o);
  const hb = vmText.heartbeat(o);
  if (!tools && !hb) return <span className="text-ink-subtle">{DASH}</span>;
  const parts = [tools ? ti(`s1.tools.${tools}`) : null, hb ? ti(`s1.hb.${hb}`) : null].filter(
    (x): x is string => !!x && !x.startsWith('infra.'),
  );
  const text = parts.join(' · ') || [tools, hb].filter(Boolean).join(' · ');
  return (
    <span className="block truncate" title={text}>
      {text}
    </span>
  );
}

export function SnapshotsCell({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  const n = vmText.snapCount(o);
  const age = vmText.snapAge(o);
  if (n === null) return <span className="text-ink-subtle">{DASH}</span>;
  if (n === 0) return <span className="text-ink-muted">{ti('s1.cell.snapNone')}</span>;
  return (
    <span
      className="num whitespace-nowrap"
      title={age !== null ? ti('s1.cell.days', { count: Math.floor(age) }) : undefined}
    >
      {age !== null ? ti('s1.cell.snap', { count: n, days: formatNumber(Math.floor(age), 0) }) : n}
    </span>
  );
}

export function ListCell({ items, ltr }: { items: string[]; ltr?: boolean }) {
  if (!items.length) return <span className="text-ink-subtle">{DASH}</span>;
  const text = items.join(', ');
  return (
    <bdi dir={ltr ? 'ltr' : 'auto'} className="block truncate" title={text}>
      {text}
    </bdi>
  );
}

/** The device link of a promoted VM. */
export function DeviceLink({ o }: { o: InfraObject }) {
  const ti = useInfraT();
  if (!o.device) return null;
  return (
    <Link
      to={`/devices/${o.device.id}`}
      data-testid="vm-device"
      aria-label={ti('s1.openDevice', { name: o.device.name })}
      title={ti('s1.openDevice', { name: o.device.name })}
      className="inline-block max-w-full truncate text-sm font-medium text-accent-ink hover:underline"
    >
      <bdi dir="auto">{o.device.name}</bdi>
    </Link>
  );
}
