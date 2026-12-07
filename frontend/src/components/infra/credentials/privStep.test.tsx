// [infra-S3] owner finding, WinRM test against Windows Server 2025 (step 7): the privileges step
// showed the raw state `excess`. The privilege states are said in en / he (every kind's test writes
// the report's state as that step's detail), and `excess` is a warning (passed, but the account
// should have fewer rights) with its entries named.
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { DashWrap } from '../../../test/dash';
import { TestSteps } from './HttpApiTestDialog';

const report = (over: Partial<PrivilegeReport> = {}): PrivilegeReport =>
  ({
    state: 'excess',
    method: 'check_access',
    excess: [
      {
        privilege: 'registry write: HKLM\\SYSTEM\\CurrentControlSet\\Services',
        entities: [],
        more: 0,
      },
      {
        privilege: 'member of Administrators',
        entities: [],
        more: 0,
        privilege_l10n: { en: 'member of Administrators', he: 'חבר בקבוצה Administrators' },
      },
    ],
    digest: 'a'.repeat(64),
    notes: [],
    checked_at: '2026-12-07T08:00:00Z',
    blocking: false,
    ...over,
  }) as PrivilegeReport;

const steps = (detail: string) => [
  { step: 'query', ok: true, detail: 'Microsoft Windows Server 2025 Standard 10.0.26100', ms: 40 },
  { step: 'privileges', ok: true, detail, ms: 60 },
];
const showSteps = (detail: string, privileges?: PrivilegeReport) =>
  render(
    <DashWrap>
      <TestSteps steps={steps(detail)} testId="winrm-test-steps" privileges={privileges} />
    </DashWrap>,
  );
const privLi = () => within(screen.getByTestId('winrm-test-steps')).getAllByRole('listitem')[1];

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('[infra-S3] owner: the privileges step', () => {
  it('excess: passed with a warning, the words, and the entries (no raw "excess")', () => {
    showSteps('excess', report());
    const li = privLi();
    expect(li).toHaveAttribute('data-ok', 'true');
    expect(li).toHaveAttribute('data-warn', 'true');
    expect(li.querySelector('.font-medium')!.textContent).toBe(
      'Privileges: passed, with a warning',
    );
    const d = within(li).getByTestId('test-step-detail');
    expect(d).toHaveAttribute('data-detail', 'priv.excess');
    expect(d.textContent).toContain('More permissions than needed');
    expect(within(li).getByTestId('test-step-excess').textContent).toBe(
      'registry write: HKLM\\SYSTEM\\CurrentControlSet\\Services, member of Administrators',
    );
    expect(li.textContent).not.toMatch(/\bexcess\b/);
    expect(li.querySelector('.text-status-warning')).not.toBeNull();
  });

  it('excess, he: the Hebrew words and the entry in Hebrew', async () => {
    await i18n.changeLanguage('he');
    showSteps('excess', report());
    const li = privLi();
    expect(within(li).getByTestId('test-step-detail').textContent).toContain('יותר הרשאות מהנדרש');
    expect(li.querySelector('.font-medium')!.textContent).toBe('הרשאות: עבר, עם אזהרה');
    expect(within(li).getByTestId('test-step-excess').textContent).toContain(
      'חבר בקבוצה Administrators',
    );
    expect(li.textContent).not.toMatch(/\bexcess\b/);
  });

  it('excess with many entries: the first three and "and N more"', () => {
    const many = Array.from({ length: 5 }, (_, i) => ({
      privilege: `Set-Thing${i}`,
      entities: [],
      more: 0,
    }));
    showSteps('excess', report({ excess: many }));
    const d = within(privLi()).getByTestId('test-step-detail');
    expect(d.textContent).toContain('Set-Thing0, Set-Thing1, Set-Thing2');
    expect(d.textContent).not.toContain('Set-Thing3');
    expect(d.textContent).toContain('and 2 more');
  });

  it('excess without a report (e.g. the entries withheld): the words only, still a warning', () => {
    showSteps('excess');
    const li = privLi();
    expect(li).toHaveAttribute('data-warn', 'true');
    expect(within(li).queryByTestId('test-step-excess')).toBeNull();
    expect(within(li).getByTestId('test-step-detail').textContent).toBe(
      'More permissions than needed',
    );
  });

  it.each([
    ['read_only', 'Read-only (as recommended)', 'קריאה בלבד (כמומלץ)', false],
    ['unknown', 'The permissions could not be read', 'לא ניתן היה לקרוא את ההרשאות', true],
    ['not_checked', 'The permissions were not checked', 'ההרשאות לא נבדקו', false],
  ])('%s: en / he words; warning=%s', async (state, en, he, warn) => {
    const { unmount } = showSteps(
      state,
      report({ state: state as PrivilegeReport['state'], excess: [] }),
    );
    let li = privLi();
    expect(within(li).getByTestId('test-step-detail').textContent).toBe(en);
    expect(li.hasAttribute('data-warn')).toBe(warn);
    unmount();
    await i18n.changeLanguage('he');
    showSteps(state);
    li = privLi();
    expect(within(li).getByTestId('test-step-detail').textContent).toBe(he);
  });

  it('a failed privileges step keeps its raw (server) detail and is not a warning', () => {
    render(
      <DashWrap>
        <TestSteps
          steps={[{ step: 'privileges', ok: false, detail: 'WsmanError: access denied', ms: 3 }]}
        />
      </DashWrap>,
    );
    const li = within(screen.getByTestId('http-test-steps')).getByRole('listitem');
    expect(li).toHaveAttribute('data-ok', 'false');
    expect(li.hasAttribute('data-warn')).toBe(false);
    expect(li.textContent).toContain('WsmanError: access denied');
  });

  it('PSRP "more than the approved commands" is a warning too', () => {
    render(
      <DashWrap>
        <TestSteps
          steps={[{ step: 'commands', ok: true, detail: 'more than the approved commands', ms: 3 }]}
        />
      </DashWrap>,
    );
    expect(within(screen.getByTestId('http-test-steps')).getByRole('listitem')).toHaveAttribute(
      'data-warn',
      'true',
    );
  });
});
