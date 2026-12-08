// [infra-S1] S1-F7: the vendor-support text next to a binding's version badge (api.md `Binding.support`,
// data-model § Support phases, S1 decisions 6 / 7): "vendor-supported — <phase> until <date>", "out of
// vendor support since <date> — best effort", and the notice "vendor support ends in N days". Without
// `support` (an older server, no detected version, no phases) nothing is added: today's badge alone.
import { useTranslation } from 'react-i18next';
import type { BindingSupport } from '../../../api/infra';
import { useInfraT } from '../../../i18n/infra';
import { REDUCED_PHASES } from './VersionBadge';

/** "2 Apr 2027" for a calendar date (no time of day, no time-zone shift). */
export function supportDate(d: string, lang: string): string {
  const v = new Date(`${d.slice(0, 10)}T12:00:00Z`);
  return Number.isNaN(v.getTime())
    ? d
    : new Intl.DateTimeFormat(lang.startsWith('he') ? 'he-IL' : 'en-GB', {
        dateStyle: 'medium',
        timeZone: 'UTC',
      }).format(v);
}

export function phaseName(ti: ReturnType<typeof useInfraT>, phase: string): string {
  const k = `s1.support.phase.${phase}`;
  const s = ti(k);
  return s === `infra.${k}` ? phase : s;
}

export function SupportText({ support }: { support: BindingSupport | null | undefined }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  if (!support) return null;
  const date = (d: string) => supportDate(d, i18n.language);
  const text = support.ended
    ? ti('s1.support.endedSince', { date: support.support_ends ? date(support.support_ends) : '' })
    : !support.phase
      ? ti('s1.support.supportedPlain')
      : REDUCED_PHASES.has(support.phase) // reduced support: never "vendor-supported"
        ? support.phase_ends
          ? ti('s1.support.reducedUntil', {
              text: ti(`s1.support.reduced.${support.phase}`),
              date: date(support.phase_ends),
            })
          : ti('s1.support.reducedOpen', { text: ti(`s1.support.reduced.${support.phase}`) })
        : support.phase_ends
          ? ti('s1.support.supportedUntil', {
              phase: phaseName(ti, support.phase),
              date: date(support.phase_ends),
            })
          : ti('s1.support.supportedOpen', { phase: phaseName(ti, support.phase) });
  const reduced = !support.ended && !!support.phase && REDUCED_PHASES.has(support.phase);
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-1">
      <span
        className={reduced ? 'text-[13px] text-status-warning' : 'text-[13px] text-ink-muted'}
        data-testid="support-text"
        data-ended={support.ended}
        data-reduced={reduced || undefined}
      >
        {text}
      </span>
      {support.notice && !support.ended && support.days_left !== null && (
        <span
          className="rounded-full bg-status-warning-soft px-2 py-0.5 text-[12px] font-semibold text-status-warning"
          data-testid="support-notice"
        >
          {support.days_left <= 0
            ? ti('s1.support.noticeToday')
            : ti('s1.support.notice', { count: support.days_left })}
        </span>
      )}
    </span>
  );
}
