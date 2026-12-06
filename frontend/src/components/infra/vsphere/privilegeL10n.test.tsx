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
    const agent = () =>
      screen.getAllByTestId('priv-note').find((l) => l.dataset.note === 'agent_own_jobs')!;
    const line = agent();
    expect(line).toHaveAttribute('data-tone', 'info');
    expect(line).toHaveTextContent(
      'This role also lets the login create and manage its own SQL Agent jobs (they run with its own rights only). NetworkMonitor only reads: it never creates or changes jobs.',
    );
    expect(screen.getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    expect(screen.queryByTestId('vs-priv-blocking')).toBeNull();
    unmount();
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={ro} source="db" />);
    const heLine = agent();
    expect(within(heLine).getByText(/ליצור ולנהל משימות SQL Agent משלו/)).toBeTruthy();
    expect(hebrewOnly(heLine.textContent ?? '', ['NetworkMonitor', 'SQL Agent', 'Agent'])).toBe(
      true,
    );
  });
});

describe('SQL Server database notes (shown, not filtered out)', () => {
  const dbs = ['qa_hr', 'qa_fin', 'sales', 'hr2', 'ops', 'arch', 'old'];
  const sql = report({ state: 'read_only', method: 'sql_permissions', excess: [], digest: null,
    notes: ['databases_skipped: 3', ...dbs.map((d) => `database_unreadable: ${d}`),
      'database_not_checked: we]ird'] }); // prettier-ignore
  const lines = (): Record<string, HTMLElement> =>
    Object.fromEntries(screen.getAllByTestId('priv-note').map((l) => [l.dataset.note, l]));

  it('en: one line per note, its tone, its data within the report limits', () => {
    render(<PrivilegeReportView report={sql} source="db" />);
    const l = lines();
    expect(Object.keys(l)).toEqual([
      'databases_skipped',
      'database_unreadable',
      'database_not_checked',
    ]);
    expect(l.databases_skipped).toHaveAttribute('data-tone', 'info');
    expect(l.databases_skipped).toHaveTextContent(
      'Information: databases left out by the skip rule',
    );
    expect(l.databases_skipped).toHaveTextContent('kept out of this check: 3.');
    expect(within(l.databases_skipped).queryByTestId('priv-note-data')).toBeNull();
    expect(l.database_unreadable).toHaveAttribute('data-tone', 'warning');
    expect(l.database_unreadable).toHaveTextContent('Warning: some databases could not be checked');
    // the first five names (the entity limit of an excess entry), then a count
    expect(within(l.database_unreadable).getByTestId('priv-note-data')).toHaveTextContent(
      'Databases: qa_hr, qa_fin, sales, hr2, ops and 2 more',
    );
    expect(l.database_not_checked).toHaveAttribute('data-tone', 'warning');
    expect(l.database_not_checked).toHaveTextContent('Warning: some databases were not checked');
    expect(l.database_not_checked).toHaveTextContent('Databases: we]ird');
    expect(screen.getByTestId('vs-priv-state')).toHaveAttribute('data-state', 'read_only');
    expect(screen.queryByTestId('vs-priv-blocking')).toBeNull();
  });

  it('he: the same notes in Hebrew, the names and the count kept as data', async () => {
    await i18n.changeLanguage('he');
    render(<PrivilegeReportView report={sql} source="db" />);
    const l = lines();
    expect(l.databases_skipped).toHaveTextContent(
      'לידיעה: מסדי נתונים שכלל הדילוג השאיר מחוץ לבדיקה',
    );
    expect(l.database_unreadable).toHaveTextContent('אזהרה: לא ניתן היה לבדוק חלק ממסדי הנתונים');
    expect(l.database_unreadable).toHaveTextContent('qa_hr, qa_fin, sales, hr2, ops ועוד שניים');
    expect(l.database_not_checked).toHaveTextContent('אזהרה: חלק ממסדי הנתונים לא נבדקו');
    expect(l.database_unreadable).toHaveAttribute('data-tone', 'warning');
    expect(l.databases_skipped).toHaveAttribute('data-tone', 'info');
    for (const line of Object.values(l)) {
      expect(hebrewOnly(line.textContent ?? '', [...dbs, 'we]ird', 'SQL'])).toBe(true);
    }
  });

  it('the database list refused: a warning line without data', () => {
    render(
      <PrivilegeReportView report={report({ notes: ['databases_unreadable'] })} source="db" />,
    );
    const line = screen.getByTestId('priv-note');
    expect(line).toHaveAttribute('data-note', 'databases_unreadable');
    expect(line).toHaveAttribute('data-tone', 'warning');
    expect(line).toHaveTextContent('Warning: the list of databases could not be read');
  });

  it('a caller that shows a note itself can leave it out (the skip-rule line of the SQL card)', () => {
    render(<PrivilegeReportView report={sql} source="db" omitNotes={['databases_skipped']} />);
    expect(Object.keys(lines())).toEqual(['database_unreadable', 'database_not_checked']);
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

  it('infra_object_change (and every other infra kind): the same field, he', async () => {
    const obj: NmEvent = {
      ...ev,
      kind: 'infra_object_change' as NmEvent['kind'],
      message: 'VM x: powered off (powered off by u)',
      message_l10n: {
        en: 'VM x: powered off (powered off by u)',
        he: 'מכונה וירטואלית x: מצב ההפעלה: כבוי (כובה על ידי u)',
      },
    };
    const { result, rerender } = renderHook(() => useEventMessage());
    expect(result.current(obj)).toBe('VM x: powered off (powered off by u)');
    await i18n.changeLanguage('he');
    rerender();
    expect(result.current(obj)).toBe('מכונה וירטואלית x: מצב ההפעלה: כבוי (כובה על ידי u)');
    expect(hebrewOnly(result.current(obj), ['x', 'u'])).toBe(true);
    const older: NmEvent = { ...obj }; // no text of the server's own: the key is absent
    delete older.message_l10n;
    expect(result.current(older)).toBe(obj.message);
  });
});
