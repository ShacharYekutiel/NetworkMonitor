// [infra-S1] S1-F7 (S1 decisions 6 / 7; api.md `Binding.support`, `support_phases`, `coverage_note`):
// the support text for each phase, "out of vendor support since", the "ends in N days" notice, an
// older server without `support` (today's badge alone), and the Templates page phase list with paid
// ESU / self-service marked as not counted and the coverage note; he / en, phone.
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { SUPPORT_PHASES, type BindingSupport, type SupportPhaseRange } from '../../../api/infra';
import { stubViewport } from '../../../test/dash';
import { SupportPhasesTable } from '../templates/SupportPhasesTable';
import { SupportText } from './SupportText';
import { VersionBadge } from './VersionBadge';

const sup = (extra: Partial<BindingSupport> = {}): BindingSupport => ({
  range: '>=7.0,<8.0',
  phase: 'technical_guidance',
  phase_ends: '2027-04-02',
  support_ends: '2027-04-02',
  ended: false,
  days_left: 120,
  notice: false,
  ...extra,
});

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F7 support text', () => {
  it.each([
    ['general', 'vendor-supported — general support until 11 Oct 2027'],
    ['mainstream', 'vendor-supported — mainstream support until 11 Oct 2027'],
    ['extended', 'vendor-supported — extended support until 11 Oct 2027'],
    ['technical_guidance', 'vendor-supported — technical guidance until 11 Oct 2027'],
    ['limited', 'vendor-supported — limited support until 11 Oct 2027'],
  ])('%s', (phase, text) => {
    render(<SupportText support={sup({ phase, phase_ends: '2027-10-11' })} />);
    expect(screen.getByTestId('support-text')).toHaveTextContent(text);
  });

  it('every phase id has a label in both languages', async () => {
    for (const lang of ['en', 'he']) {
      await i18n.changeLanguage(lang);
      for (const p of SUPPORT_PHASES)
        expect(i18n.t(`infra.s1.support.phase.${p}`)).not.toBe(`infra.s1.support.phase.${p}`);
    }
  });

  it('an open phase, and no phase at all', () => {
    const { rerender } = render(
      <SupportText support={sup({ phase: 'general', phase_ends: null, support_ends: null })} />,
    );
    expect(screen.getByTestId('support-text')).toHaveTextContent(
      'vendor-supported — general support, no end date announced',
    );
    rerender(<SupportText support={sup({ phase: null, phase_ends: null })} />);
    expect(screen.getByTestId('support-text')).toHaveTextContent(/^vendor-supported$/);
  });

  it('ended: "out of vendor support since" with the date, no notice', () => {
    render(
      <SupportText
        support={sup({ ended: true, phase: null, phase_ends: null, days_left: null, notice: true })}
      />,
    );
    const t = screen.getByTestId('support-text');
    expect(t).toHaveAttribute('data-ended', 'true');
    expect(t).toHaveTextContent('out of vendor support since 2 Apr 2027 — best effort');
    expect(screen.queryByTestId('support-notice')).toBeNull();
  });

  it('the notice within infra_support_end_notice_days', () => {
    const { rerender } = render(<SupportText support={sup({ notice: true, days_left: 45 })} />);
    expect(screen.getByTestId('support-notice')).toHaveTextContent(
      'vendor support ends in 45 days',
    );
    rerender(<SupportText support={sup({ notice: true, days_left: 1 })} />);
    expect(screen.getByTestId('support-notice')).toHaveTextContent('vendor support ends in 1 day');
    rerender(<SupportText support={sup({ notice: true, days_left: 0 })} />);
    expect(screen.getByTestId('support-notice')).toHaveTextContent('vendor support ends today');
    rerender(<SupportText support={sup({ notice: false, days_left: 45 })} />);
    expect(screen.queryByTestId('support-notice')).toBeNull();
  });

  it('an older server without `support` (or null): today’s badge alone', () => {
    const { container } = render(
      <>
        <VersionBadge status="supported" />
        <SupportText support={undefined} />
        <SupportText support={null} />
      </>,
    );
    expect(screen.getByTestId('version-badge')).toHaveTextContent('Vendor-supported');
    expect(container.querySelector('[data-testid="support-text"]')).toBeNull();
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(<SupportText support={sup({ notice: true, days_left: 30 })} />);
    expect(screen.getByTestId('support-text')).toHaveTextContent('בתמיכת היצרן — הנחיה טכנית עד');
    expect(screen.getByTestId('support-notice')).toHaveTextContent(
      'תמיכת היצרן מסתיימת בעוד 30 ימים',
    );
  });
});

const ranges: SupportPhaseRange[] = [
  {
    range: '>=7.0,<8.0',
    phases: [
      { phase: 'general', ends: '2025-10-02', counted: true },
      { phase: 'technical_guidance', ends: '2027-04-02', counted: true },
      { phase: 'paid_esu', ends: '2028-04-02', counted: false },
    ],
    support_ends: '2027-04-02',
  },
  {
    range: '>=8.0,<9.0',
    phases: [{ phase: 'general', ends: null, counted: true }],
    support_ends: null,
  },
];

describe('[infra-S1] S1-F7 Templates page phase list', () => {
  it('phases with dates, not-counted marks, the derived end, the coverage note', () => {
    render(
      <SupportPhasesTable
        ranges={ranges}
        note={{
          en: 'Dates from a secondary source; not yet checked at the vendor.',
          he: 'תאריכים ממקור משני.',
        }}
      />,
    );
    const r = screen.getAllByTestId('tpl-support-range');
    expect(r).toHaveLength(2);
    const phases = within(r[0]).getAllByTestId('tpl-support-phase');
    expect(phases.map((p) => p.textContent)).toEqual([
      'general support until 2 Oct 2025',
      'technical guidance until 2 Apr 2027',
      'paid extended security updates until 2 Apr 2028 (not counted as vendor support)',
    ]);
    expect(phases[2]).toHaveAttribute('data-counted', 'false');
    expect(within(r[0]).getByTestId('tpl-support-ends')).toHaveTextContent(
      'Vendor support ends: 2 Apr 2027',
    );
    expect(within(r[1]).getByTestId('tpl-support-phase')).toHaveTextContent(
      'general support, no end date',
    );
    expect(within(r[1]).getByTestId('tpl-support-ends')).toHaveTextContent('no end date');
    expect(screen.getByTestId('tpl-support-note')).toHaveTextContent(
      'not yet checked at the vendor',
    );
  });

  it('nothing for a template without phases or an older server', () => {
    const { container } = render(
      <>
        <SupportPhasesTable ranges={[]} note={null} />
        <SupportPhasesTable ranges={undefined} note={undefined} />
      </>,
    );
    expect(container.innerHTML).toBe('');
  });

  it('Hebrew at phone width: a list, ranges isolated left-to-right', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    render(<SupportPhasesTable ranges={ranges} note={null} />);
    expect(screen.getByText('תמיכת היצרן לפי גרסה')).toBeInTheDocument();
    expect(screen.getAllByTestId('tpl-support-phase')[2]).toHaveTextContent('לא נחשב תמיכת יצרן');
    expect(screen.getByText('>=7.0,<8.0').closest('bdi')).toHaveAttribute('dir', 'ltr');
  });
});
