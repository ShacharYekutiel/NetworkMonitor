// [infra] Owner test round: privilege-report entries and notes in the viewer's language. WinRM /
// ONTAP / SQL Server entries come with `privilege_l10n` (names stay as they are); a vendor
// identifier without one stays a code; the cluster access notes and the SQL Agent note (owner
// item 58) are shown as information lines in en and he, never as a warning or a block. Also the
// `infra_attr_change` event (the cluster role's OwnerNode change) shown from `message_l10n`.
import { afterEach, describe, expect, it } from 'vitest';
import { render, renderHook, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import en from '../../../i18n/locales/infra.en.json';
import he from '../../../i18n/locales/infra.he.json';
import { PRIVILEGE_NOTES } from '../../../api/infraStorage';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import type { NmEvent } from '../../../api/types';
import { useEventMessage } from '../../EventList';
import { PrivilegeReportView, privilegeText } from './PrivilegeReport';

const LATIN = /[A-Za-z]/;

/** No English left once the data values and product names are taken out. */
function hebrewOnly(text: string, data: string[]): boolean {
  let rest = text;
  for (const v of [...data].sort((a, b) => b.length - a.length)) rest = rest.split(v).join('');
  return /[א-ת]/.test(text) && !LATIN.test(rest);
}

const report = (over: Partial<PrivilegeReport> = {}): PrivilegeReport => ({
  state: 'excess',
  method: 'check_access',
  excess: [
    {
      privilege: 'member of Administrators',
      entities: [],
      more: 0,
      privilege_l10n: { en: 'member of Administrators', he: 'חבר בקבוצה Administrators' },
    },
    {
      privilege: 'cluster full access',
      entities: [],
      more: 0,
      privilege_l10n: { en: 'cluster full access', he: 'גישה מלאה לאשכול' },
    },
    { privilege: 'VirtualMachine.Interact.PowerOff', entities: [], more: 0, privilege_l10n: null },
  ],
  digest: 'ab'.repeat(32),
  checked_at: null,
  blocking: false,
  message_l10n: {
    en: 'The account has 3 rights beyond read',
    he: 'לחשבון יש 3 הרשאות מעבר לקריאה',
  },
  notes: ['cluster_access_unknown', 'cluster_access_via_group_unknown'],
  ...over,
});

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('privilege entries', () => {
  it('he: the entries in Hebrew with the names kept; a vendor identifier stays a code', async () => {
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={report()} source="winrm" />);
    const items = screen.getAllByTestId('vs-priv-item');
    expect(items[0]).toHaveTextContent('חבר בקבוצה Administrators');
    expect(items[0]).not.toHaveTextContent('member of');
    expect(items[1]).toHaveTextContent('גישה מלאה לאשכול');
    expect(items[2].querySelector('code')).toHaveTextContent('VirtualMachine.Interact.PowerOff');
    expect(hebrewOnly(items[0].textContent ?? '', ['Administrators'])).toBe(true);
  });

  it('en: the English entries', () => {
    render(<PrivilegeReportView report={report()} source="winrm" />);
    const items = screen.getAllByTestId('vs-priv-item');
    expect(items[0]).toHaveTextContent('member of Administrators');
    expect(items[1]).toHaveTextContent('cluster full access');
  });

  it('an older server without privilege_l10n: the entry as sent', () => {
    expect(
      privilegeText({ privilege: 'role admin (predefined)', entities: [], more: 0 }, 'he'),
    ).toBe('role admin (predefined)');
  });
});

describe('privilege notes', () => {
  it('every note this build knows has a title and a body in en and he', () => {
    const notes = (l: typeof en) =>
      l.s2.priv.note as Record<string, { title: string; body: string }>;
    for (const n of PRIVILEGE_NOTES) {
      expect(notes(en)[n]?.title, n).toBeTruthy();
      expect(notes(en)[n]?.body, n).toBeTruthy();
      expect(notes(he)[n]?.title, n).toMatch(/[א-ת]/);
      expect(notes(he)[n]?.body, n).toMatch(/[א-ת]/);
    }
  });

  it('he: the cluster access notes are information lines in Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={report()} source="winrm" />);
    const lines = screen.getAllByTestId('priv-note');
    expect(lines.map((l) => l.getAttribute('data-note'))).toEqual([
      'cluster_access_unknown',
      'cluster_access_via_group_unknown',
    ]);
    expect(lines[0]).toHaveTextContent('לא ניתן היה לקרוא את הגישה של החשבון לאשכול');
    expect(lines[1]).toHaveTextContent('לקבוצה יש גישה מלאה לאשכול');
    for (const l of lines) {
      expect(hebrewOnly(l.textContent ?? '', ['Failover Cluster Manager', 'Failover'])).toBe(true);
    }
  });

  it('owner item 58: the SQL Agent note on a read-only login, not a warning', async () => {
    const ro = report({ state: 'read_only', method: 'sql_permissions', excess: [], digest: null,
      notes: ['agent_own_jobs', 'databases_skipped: 2'] }); // prettier-ignore
    const { unmount } = render(<PrivilegeReportView report={ro} source="db" />);
    const line = screen.getByTestId('priv-note');
    expect(line).toHaveAttribute('data-note', 'agent_own_jobs');
    expect(line).toHaveTextContent(
      'This role also lets the login create and manage its own SQL Agent jobs (they run with its own rights only). NetworkMonitor only reads: it never creates or changes jobs.',
    );
    expect(screen.getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    expect(screen.queryByTestId('vs-priv-blocking')).toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={ro} source="db" />);
    const heLine = screen.getByTestId('priv-note');
    expect(within(heLine).getByText(/ליצור ולנהל משימות SQL Agent משלו/)).toBeTruthy();
    expect(hebrewOnly(heLine.textContent ?? '', ['NetworkMonitor', 'SQL Agent', 'Agent'])).toBe(
      true,
    );
  });
});

describe('infra_attr_change event', () => {
  const ev: NmEvent = {
    id: 1,
    time: '2026-12-06T10:00:00Z',
    kind: 'infra_attr_change' as NmEvent['kind'],
    sensor_id: null,
    device_id: 4,
    group_id: null,
    sensor_name: null,
    device_name: 'CLU',
    old_status: null,
    new_status: null,
    message: 'QA-FS01: OwnerNode NODE-2 → NODE-3',
    message_l10n: {
      en: 'QA-FS01: OwnerNode NODE-2 → NODE-3',
      he: 'QA-FS01: התפקיד עבר מהצומת NODE-2 לצומת NODE-3',
    },
    in_maintenance: false,
  };

  it('shown in the viewer language; message without message_l10n as before', async () => {
    const { result, rerender } = renderHook(() => useEventMessage());
    expect(result.current(ev)).toBe('QA-FS01: OwnerNode NODE-2 → NODE-3');
    await i18n.changeLanguage('he');
    rerender();
    const text = result.current(ev);
    expect(text).toBe('QA-FS01: התפקיד עבר מהצומת NODE-2 לצומת NODE-3');
    expect(hebrewOnly(text, ['QA-FS01', 'NODE-2', 'NODE-3'])).toBe(true);
    expect(result.current({ ...ev, message_l10n: null })).toBe(ev.message);
  });
});
