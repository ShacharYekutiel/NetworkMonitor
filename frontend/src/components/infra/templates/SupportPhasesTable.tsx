// [infra-S1] S1-F7: per version range of a template, the vendor's support phases with their end
// dates (`ServiceTemplateListItem.support_phases`), which ones count as vendor support (paid ESU and
// self-service do not, S1 decision 7), the derived end of vendor support, and the template's
// `coverage_note` (where the dates come from). A list, so it reads the same at phone width.
import { useTranslation } from 'react-i18next';
import type { L10n } from '../../../api/dashboards';
import type { SupportPhaseRange } from '../../../api/infra';
import { serverText, useInfraT } from '../../../i18n/infra';
import { phaseName, supportDate } from '../bindings/SupportText';

export function SupportPhasesTable({
  ranges,
  note,
}: {
  ranges: SupportPhaseRange[] | undefined;
  note: L10n | null | undefined;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  if (!ranges?.length) return null;
  const date = (d: string) => supportDate(d, i18n.language);
  const noteText = note ? serverText('', note, i18n.language) : '';
  return (
    <section className="grid gap-1.5" data-testid="tpl-support">
      <h4 className="m-0 text-[13px] font-semibold">{ti('s1.support.table')}</h4>
      <ul className="m-0 grid list-none gap-1.5 p-0 text-[13px]">
        {ranges.map((r) => (
          <li
            key={r.range}
            className="grid gap-0.5 rounded-lg bg-chip px-3 py-2"
            data-testid="tpl-support-range"
            data-range={r.range}
          >
            <span>
              <span className="text-ink-muted">{ti('s1.support.range')}: </span>
              <bdi dir="ltr" className="font-medium">
                {r.range}
              </bdi>
            </span>
            <ol className="m-0 grid list-none gap-0.5 p-0">
              {r.phases.map((p) => (
                <li
                  key={`${p.phase}-${p.ends ?? 'open'}`}
                  data-testid="tpl-support-phase"
                  data-counted={p.counted}
                  className={p.counted ? '' : 'text-ink-muted'}
                >
                  {p.ends
                    ? ti('s1.support.until', { phase: phaseName(ti, p.phase), date: date(p.ends) })
                    : ti('s1.support.open', { phase: phaseName(ti, p.phase) })}
                  {!p.counted && <> ({ti('s1.support.notCounted')})</>}
                </li>
              ))}
            </ol>
            <span data-testid="tpl-support-ends">
              <span className="text-ink-muted">{ti('s1.support.supportEnds')}: </span>
              {r.support_ends ? date(r.support_ends) : ti('s1.support.noEnd')}
            </span>
          </li>
        ))}
      </ul>
      {noteText && (
        <p className="m-0 text-[12.5px] text-ink-muted" data-testid="tpl-support-note">
          {ti('s1.support.note')}: <bdi dir="auto">{noteText}</bdi>
        </p>
      )}
    </section>
  );
}
