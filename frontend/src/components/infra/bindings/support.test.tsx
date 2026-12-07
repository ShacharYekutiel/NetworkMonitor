// [infra-S1] S1-F7 (S1 decisions 6 / 7; api.md `Binding.support`, `support_phases`, `coverage_note`):
// the support text for each phase, "out of vendor support since", the "ends in N days" notice, an
// older server without `support` (today's badge alone), and the Templates page phase list with paid
// ESU / self-service marked as not counted and the coverage note; he / en, phone.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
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
    // ONTAP 9.12.1P5 round, finding 5: every reduced phase has its own line
    ['extended', 'extended support (security updates only) — until 11 Oct 2027'],
    // ESXi finding 5: general support has ended; the line must not read "vendor-supported"
    ['technical_guidance', 'technical guidance only (general support ended) — until 11 Oct 2027'],
    ['limited', 'limited support (fixes for critical issues only) — until 11 Oct 2027'],
    ['full', 'vendor-supported — full support until 11 Oct 2027'],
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
    expect(screen.getByTestId('support-text')).toHaveTextContent(
      'הנחיה טכנית בלבד (התמיכה הכללית הסתיימה) — עד',
    );
    expect(screen.getByTestId('support-text')).not.toHaveTextContent('בתמיכת היצרן');
    expect(screen.getByTestId('support-notice')).toHaveTextContent(
      'תמיכת היצרן מסתיימת בעוד 30 ימים',
    );
  });
});

describe('ESXi finding 5: technical guidance is not "vendor-supported"', () => {
  it('the support text: technical guidance only, with or without an end date', () => {
    const { rerender } = render(<SupportText support={sup()} />);
    const t = () => screen.getByTestId('support-text');
    expect(t()).toHaveTextContent(
      /^technical guidance only \(general support ended\) — until 2 Apr 2027$/,
    );
    rerender(<SupportText support={sup({ phase_ends: null, support_ends: null })} />);
    expect(t()).toHaveTextContent(
      'technical guidance only (general support ended), no end date announced',
    );
  });

  it('the badge: its own label and a warning tone, en / he', async () => {
    const { rerender } = render(<VersionBadge status="supported" phase="technical_guidance" />);
    const b = () => screen.getByTestId('version-badge');
    expect(b()).toHaveTextContent('Technical guidance only (general support ended)');
    expect(b()).toHaveAttribute('data-status', 'supported');
    expect(b()).toHaveAttribute('data-phase', 'technical_guidance');
    expect(b().parentElement?.className).toMatch(/status-warning/);
    await i18n.changeLanguage('he');
    rerender(<VersionBadge status="supported" phase="technical_guidance" />);
    expect(b()).toHaveTextContent('הנחיה טכנית בלבד (התמיכה הכללית הסתיימה)');
    await i18n.changeLanguage('en');
    // full / general / mainstream support keep "Vendor-supported"; an ended range stays best effort
    for (const phase of ['general', 'mainstream', 'full', null]) {
      rerender(<VersionBadge status="supported" phase={phase} />);
      expect(b()).toHaveTextContent(/^Vendor-supported$/);
    }
    rerender(<VersionBadge status="best_effort" phase="technical_guidance" />);
    expect(b()).toHaveTextContent('Out of vendor support — best effort');
  });

  it('every badge next to a support text gets its phase (vSphere, ONTAP, Windows, SQL, Exchange, SharePoint, clusters)', () => {
    const root = join(__dirname, '..');
    const files: string[] = [];
    const walk = (d: string) => {
      for (const n of readdirSync(d)) {
        const p = join(d, n);
        if (statSync(p).isDirectory()) walk(p);
        else if (p.endsWith('.tsx') && !p.includes('.test.')) files.push(p);
      }
    };
    walk(root);
    const bad: string[] = [];
    for (const f of files) {
      const text = readFileSync(f, 'utf8');
      if (!text.includes('<SupportText')) continue;
      for (const m of text.matchAll(/<VersionBadge\b[^>]*\/>/g))
        if (!m[0].includes('phase=')) bad.push(`${f}: ${m[0]}`);
    }
    expect(bad).toEqual([]);
  });
});

describe('ONTAP 9.12.1P5 round, finding 5: limited / extended are not "vendor-supported"', () => {
  it.each([
    [
      'limited',
      'Limited support (fixes for critical issues only)',
      'תמיכה מוגבלת (תיקונים לבעיות קריטיות בלבד)',
    ],
    ['extended', 'Extended support (security updates only)', 'תמיכה מורחבת (עדכוני אבטחה בלבד)'],
  ])('%s: its own badge in a warning tone, en / he', async (phase, en, he) => {
    const { rerender } = render(<VersionBadge status="supported" phase={phase} />);
    const b = () => screen.getByTestId('version-badge');
    expect(b()).toHaveTextContent(en);
    expect(b()).toHaveAttribute('data-phase', phase);
    expect(b().parentElement?.className).toMatch(/status-warning/);
    await i18n.changeLanguage('he');
    rerender(<VersionBadge status="supported" phase={phase} />);
    expect(b()).toHaveTextContent(he);
  });

  it('the owner\'s 9.12.1 line in Hebrew: no "vendor-supported" anywhere', async () => {
    await i18n.changeLanguage('he');
    render(
      <>
        <VersionBadge status="supported" phase="limited" />
        <SupportText support={sup({ phase: 'limited', phase_ends: '2028-02-28' })} />
      </>,
    );
    const line = screen.getByTestId('support-text');
    expect(line).toHaveTextContent(/^תמיכה מוגבלת \(תיקונים לבעיות קריטיות בלבד\) — עד /);
    expect(line).toHaveAttribute('data-reduced', 'true');
    expect(line.className).toMatch(/status-warning/);
    for (const el of [line, screen.getByTestId('version-badge')]) {
      expect(el).not.toHaveTextContent('בתמיכת היצרן');
      expect(el).not.toHaveTextContent('נתמך על ידי היצרן');
    }
  });

  it('an open-ended reduced phase; a full phase is not marked reduced', () => {
    const { rerender } = render(
      <SupportText support={sup({ phase: 'extended', phase_ends: null, support_ends: null })} />,
    );
    expect(screen.getByTestId('support-text')).toHaveTextContent(
      'extended support (security updates only), no end date announced',
    );
    rerender(<SupportText support={sup({ phase: 'full', phase_ends: '2027-10-11' })} />);
    expect(screen.getByTestId('support-text')).not.toHaveAttribute('data-reduced');
  });

  it('every counted, non-general phase of SUPPORT_PHASES has its own badge and line text', async () => {
    const full = new Set(['general', 'mainstream']);
    const notCounted = new Set(['self_service', 'paid_esu']);
    for (const lang of ['en', 'he']) {
      await i18n.changeLanguage(lang);
      for (const p of SUPPORT_PHASES) {
        if (full.has(p) || notCounted.has(p)) continue;
        expect(i18n.t(`infra.f0.version.${p}`)).not.toBe(`infra.f0.version.${p}`);
        expect(i18n.t(`infra.s1.support.reduced.${p}`)).not.toBe(`infra.s1.support.reduced.${p}`);
      }
    }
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

  it('Hebrew at phone width: a list, ranges isolated as LTR text', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    render(<SupportPhasesTable ranges={ranges} note={null} />);
    expect(screen.getByText('תמיכת היצרן לפי גרסה')).toBeInTheDocument();
    expect(screen.getAllByTestId('tpl-support-phase')[2]).toHaveTextContent('לא נחשב תמיכת יצרן');
    expect(screen.getByText('>=7.0,<8.0').closest('bdi')).toHaveAttribute('dir', 'ltr');
  });
});
