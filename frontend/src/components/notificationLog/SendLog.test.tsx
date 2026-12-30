// [notif-log] Send log (release 1.8.0): filters in the URL, the API query, plain-words texts for every
// documented code (en + he), the table / details / empty states, 403 hiding, live refetch, the
// notifications page tabs, the old Settings → Alerts link and the rule dialog type hints.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import type { ReactNode } from 'react';
import type { TFunction } from 'i18next';
import i18n from '../../i18n';
import en from '../../i18n/locales/en.json';
import he from '../../i18n/locales/he.json';
import type { NotificationLogRow } from '../../api/notificationLog';
import type { WsMessage } from '../../api/types';
import type { LiveSocket } from '../../api/ws';
import { LiveSocketContext } from '../../hooks/live';
import { AuthProvider } from '../../hooks/auth';
import { ToastProvider } from '../toast';
import { authRoutes, mockFetch, Wrap } from '../../test/v13';
import { SendLogDetails, SendLogSection } from './SendLog';
import { ConfigBackupsPage } from '../../pages/ConfigBackupsPage';
import { groupingEventText } from '../../lib/grouping';
import { NotificationsPage } from '../../pages/NotificationsPage';
import { SettingsPage } from '../../pages/SettingsPage';
import {
  detailsText,
  isFiltered,
  logLink,
  logQuery,
  NO_FILTERS,
  normalizeLogView,
  notificationTab,
  parseLogFilters,
  reasonText,
  sortRows,
  whatText,
  writeLogFilters,
} from '../../lib/notificationLog';
import { backupFailuresText, missedStatuses } from '../../lib/typeStatuses';
import { settingsEntries } from '../../lib/settingsIndex';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const t = i18n.t.bind(i18n) as TFunction;

const row = (o: Partial<NotificationLogRow> & { id: number }): NotificationLogRow => ({
  time: '2026-12-01T10:00:00Z',
  outcome: 'sent',
  stage: 'problem',
  reason: null,
  channel: { id: 3, name: 'Ops hook', type: 'webhook' },
  rule: { id: 5, name: 'Core down' },
  sensor: { id: 9, name: 'Ping' },
  device: { id: 7, name: 'core-sw' },
  old_status: 'up',
  new_status: 'down',
  severity: null,
  duration_ms: 420,
  transport_status: 'HTTP 204',
  error_class: null,
  error: null,
  attempt: 1,
  will_retry: false,
  incident_id: null,
  detail: null,
  ...o,
});

const ROWS: NotificationLogRow[] = [
  row({ id: 3 }),
  row({
    id: 2,
    time: '2026-12-01T09:59:00Z',
    outcome: 'failed',
    error_class: 'connection_refused',
    error: 'POST https://hooks.example/… refused',
    transport_status: null,
    incident_id: 44,
  }),
  row({
    id: 1,
    time: '2026-12-01T09:58:00Z',
    outcome: 'skipped',
    reason: 'acknowledged',
    channel: null,
    duration_ms: null,
    transport_status: null,
  }),
];

// --- the documented codes (docs/api.md § [notif-log] Types) -----------------------------------
const REASONS = [
  'no_matching_rule', 'rule_disabled', 'status_not_in_rule', 'severity_filtered',
  'not_in_rule_scope', 'rule_has_no_channels', 'acknowledged', 'maintenance', 'flapping',
  'dependency_parent_down', 'held_by_grouping', 'joined_incident', 'covered_by_incident',
  'dedupe_same_channel', 'already_attempted', 'delay_not_elapsed_then_recovered',
  'problem_not_notified', 'channel_disabled', 'channel_deleted', 'in_backup_run_report',
]; // prettier-ignore
const ERROR_CLASSES = [
  'timeout', 'dns', 'tls', 'connection_refused', 'unreachable', 'connection', 'http_4xx', 'http_5xx',
  'rate_limited', 'auth', 'smtp_rejected', 'egress_blocked', 'not_configured', 'invalid_config',
  'other',
]; // prettier-ignore
const STAGES = [
  'problem', 'recovery', 'escalation', 'reminder', 'incident_problem', 'incident_summary',
  'incident_escalation', 'incident_reminder', 'incident_update', 'incident_partial_recovery',
  'incident_recovery', 'test', 'existing_problems', 'discovery', 'report', 'digest', 'ai_note',
  'backup_run_report', 'backup_run_recovery',
]; // prettier-ignore

describe('[notif-log] texts and filters', () => {
  it('every documented reason, error class and stage has en and he words', () => {
    const sl = (d: unknown) => (d as { sendLog: Record<string, Record<string, string>> }).sendLog;
    for (const [lang, d] of [
      ['en', en],
      ['he', he],
    ] as const) {
      for (const r of REASONS) expect(sl(d).reason[r], `${lang} reason ${r}`).toBeTruthy();
      for (const c of ERROR_CLASSES) expect(sl(d).errorClass[c], `${lang} ${c}`).toBeTruthy();
      for (const s of STAGES) expect(sl(d).stage[s], `${lang} stage ${s}`).toBeTruthy();
    }
  });

  it('an unknown code is shown as is, never as an i18n key or empty', () => {
    expect(reasonText(t, 'acknowledged')).toBe('The problem was acknowledged');
    expect(reasonText(t, 'brand_new_reason')).toBe('brand_new_reason');
    expect(detailsText(t, row({ id: 1, outcome: 'skipped', reason: null }))).toBe('Not sent');
    expect(whatText(t, row({ id: 1, stage: 'shiny', old_status: null, new_status: null }))).toBe(
      'shiny',
    );
  });

  it('what / details read in plain words', () => {
    expect(whatText(t, ROWS[0])).toBe('Problem: Up → Down');
    expect(whatText(t, row({ id: 1, stage: 'test', old_status: null, new_status: null }))).toBe(
      'Test',
    );
    expect(whatText(t, row({ id: 1, stage: 'incident_problem', old_status: null }))).toBe(
      'Grouped device message: Down',
    );
    expect(detailsText(t, ROWS[0])).toBe('HTTP 204 · 420 ms');
    expect(detailsText(t, ROWS[1])).toBe(
      'The target refused the connection: POST https://hooks.example/… refused',
    );
    expect(detailsText(t, ROWS[2])).toBe('The problem was acknowledged');
  });

  it('filters round-trip through the URL and become the API query', () => {
    const f = {
      ...NO_FILTERS,
      outcomes: ['failed' as const],
      channelId: 3,
      q: 'core',
      range: '7d' as const,
      page: 2,
    };
    const p = writeLogFilters(new URLSearchParams('tab=log'), f);
    expect(p.get('tab')).toBe('log');
    expect(parseLogFilters(p)).toEqual({
      ...f,
      ruleId: undefined,
      deviceId: undefined,
      sensorId: undefined,
    });
    const now = Date.parse('2026-12-01T12:00:30Z');
    expect(logQuery(f, now)).toEqual({
      page: 2,
      page_size: 50,
      from: '2026-11-24T12:00:00.000Z',
      outcome: 'failed',
      channel_id: 3,
      q: 'core',
    });
    expect(isFiltered(NO_FILTERS)).toBe(false);
    expect(isFiltered(f)).toBe(true);
    // all three outcomes is "all": not sent as a filter
    expect(logQuery({ ...NO_FILTERS, outcomes: ['sent', 'failed', 'skipped'] }).outcome).toBe(
      undefined,
    );
    expect(logLink({ sensor: 9 })).toBe('/notifications?tab=log&log_sensor=9&log_range=7d');
  });

  it('the view preference is validated; sorting is stable', () => {
    expect(
      normalizeLogView({ hidden: ['rule', 'time', 'bogus'], sort: { col: 'x', dir: 'up' } }),
    ).toEqual({ hidden: ['rule'], sort: { col: 'time', dir: 'desc' } });
    expect(sortRows(t, ROWS, { col: 'outcome', dir: 'asc' }, 'en').map((r) => r.id)).toEqual([
      2, 1, 3,
    ]);
    expect(sortRows(t, ROWS, { col: 'time', dir: 'asc' }, 'en').map((r) => r.id)).toEqual([
      1, 2, 3,
    ]);
  });

  it('page tab: the URL wins, log filters open the log, else the stored tab', () => {
    expect(notificationTab(new URLSearchParams('tab=rules'), 'channels')).toBe('rules');
    expect(notificationTab(new URLSearchParams('log_channel=3'), 'channels')).toBe('log');
    expect(notificationTab(new URLSearchParams('tab=nope'), 'grouping')).toBe('grouping');
  });
});

// --- the section ---------------------------------------------------------------------------

function mkSocket() {
  const listeners = new Set<(m: WsMessage) => void>();
  const socket = {
    subscribe: (l: (m: WsMessage) => void) => {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    subscribeTopic: () => () => {},
  } as unknown as LiveSocket;
  const emit = (m: WsMessage) => act(() => listeners.forEach((l) => l(m)));
  return { socket, emit };
}

function Shell({
  children,
  url = '/notifications?tab=log',
  socket,
}: {
  children: ReactNode;
  url?: string;
  socket?: LiveSocket;
}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <LiveSocketContext.Provider value={socket ?? null}>
          <MemoryRouter initialEntries={[url]}>{children}</MemoryRouter>
        </LiveSocketContext.Provider>
      </ToastProvider>
    </QueryClientProvider>
  );
}

const SUMMARY = {
  hours: 24,
  since: '2026-11-30T12:00:00Z',
  counts: { sent: 12, failed: 2, skipped: 5 },
  skipped_by_reason: { acknowledged: 5 },
  channels: [],
};

/** The "is there anything at all" probe of the empty state. */
const ANY_PROBE = /[?&]page_size=1(&|$)/;

function logRoutes(items: NotificationLogRow[], total = items.length) {
  return (method: string, url: string) => {
    if (url.startsWith('/api/notification-log/summary')) return { status: 200, body: SUMMARY };
    if (url.startsWith('/api/notification-log'))
      return {
        status: 200,
        body: ANY_PROBE.test(url)
          ? { items: items.slice(0, 1), total, page: 1, page_size: 1 }
          : { items, total, page: 1, page_size: 50 },
      };
    return authRoutes(method, url);
  };
}

describe('[notif-log] send log section', () => {
  it('rows: outcome tags, channel / rule / target links, details in plain words, counts', async () => {
    mockFetch(logRoutes(ROWS));
    render(
      <Shell>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    const rows = await screen.findAllByTestId('sendlog-row');
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByTestId('sendlog-outcome')).toHaveTextContent('Sent');
    expect(within(rows[1]).getByTestId('sendlog-outcome')).toHaveTextContent('Failed');
    expect(within(rows[2]).getByTestId('sendlog-outcome')).toHaveTextContent('Not sent');
    expect(within(rows[0]).getByTestId('sendlog-what')).toHaveTextContent('Problem: Up → Down');
    expect(within(rows[0]).getByTestId('sendlog-device')).toHaveAttribute('href', '/devices/7');
    expect(within(rows[0]).getByTestId('sendlog-sensor')).toHaveAttribute('href', '/sensors/9');
    expect(within(rows[1]).getByTestId('sendlog-details')).toHaveTextContent(
      'The target refused the connection: POST https://hooks.example/… refused',
    );
    expect(within(rows[2]).getByTestId('sendlog-details')).toHaveTextContent(
      'The problem was acknowledged',
    );
    await waitFor(() => expect(screen.getByTestId('sendlog-count-sent')).toHaveTextContent('12'));
    expect(screen.getByTestId('sendlog-count-failed')).toHaveTextContent('2');
    expect(screen.getByTestId('sendlog-count-skipped')).toHaveTextContent('5');
  });

  it('details panel: attempt, retry, error and the incident link', async () => {
    mockFetch(logRoutes(ROWS));
    render(
      <Shell>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    const rows = await screen.findAllByTestId('sendlog-row');
    fireEvent.click(within(rows[1]).getByTestId('sendlog-open'));
    const panel = await screen.findByTestId('sendlog-detail');
    expect(within(panel).getByTestId('sendlog-detail-errorclass')).toHaveTextContent(
      'The target refused the connection',
    );
    expect(within(panel).getByTestId('sendlog-detail-retry')).toHaveTextContent('No');
    expect(within(panel).getByTestId('sendlog-incident-link')).toHaveAttribute(
      'href',
      '/device-incidents/44',
    );
  });

  it('a filter change goes to the API (outcome toggle, channel)', async () => {
    const calls = mockFetch(logRoutes(ROWS));
    render(
      <Shell>
        <SendLogSection channels={[{ id: 3, name: 'Ops hook' } as never]} rules={[]} />
      </Shell>,
    );
    await screen.findAllByTestId('sendlog-row');
    // untick "Sent": failed + not sent
    fireEvent.click(
      within(screen.getByTestId('sendlog-filter-outcome')).getAllByRole('checkbox')[0],
    );
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes('outcome=failed%2Cskipped'))).toBe(true),
    );
    fireEvent.change(screen.getByTestId('sendlog-filter-channel'), { target: { value: '3' } });
    await waitFor(() => expect(calls.some((c) => c.url.includes('channel_id=3'))).toBe(true));
  });

  it('Clear filters clears every filter: outcome, channel, rule, text, range, device / sensor', async () => {
    const calls = mockFetch(logRoutes(ROWS));
    render(
      <Shell url="/notifications?tab=log&log_outcome=failed&log_channel=3&log_rule=5&log_device=7&log_sensor=9&log_q=core&log_range=7d&log_page=2">
        <SendLogSection
          channels={[{ id: 3, name: 'Ops hook' } as never]}
          rules={[{ id: 5, name: 'Core down' } as never]}
        />
        <Where />
      </Shell>,
    );
    await screen.findAllByTestId('sendlog-row');
    expect(screen.getByTestId('sendlog-filter-channel')).toHaveValue('3');
    expect(screen.getByTestId('sendlog-filter-rule')).toHaveValue('5');
    fireEvent.click(screen.getByTestId('sendlog-clear'));
    await waitFor(() =>
      expect(screen.getByTestId('where')).toHaveTextContent(/^\/notifications\?tab=log$/),
    );
    expect(screen.getByTestId('sendlog-filter-channel')).toHaveValue('');
    expect(screen.getByTestId('sendlog-filter-rule')).toHaveValue('');
    expect(screen.getByTestId('sendlog-filter-q')).toHaveValue('');
    expect(screen.queryByTestId('sendlog-filter-device')).toBeNull();
    expect(screen.queryByTestId('sendlog-filter-sensor')).toBeNull();
    // the API asked without any filter (only the default 24 h window)
    await waitFor(() => {
      const last = calls.filter((c) => /page_size=50/.test(c.url)).at(-1)!.url;
      expect(last).not.toMatch(/outcome=|channel_id=|rule_id=|device_id=|sensor_id=|[?&]q=/);
    });
  });

  it('empty: nothing at all vs nothing for the filter', async () => {
    mockFetch(logRoutes([]));
    const { unmount } = render(
      <Shell>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    expect(await screen.findByTestId('sendlog-empty-all')).toBeInTheDocument();
    expect(screen.getByText('Nothing was sent or decided yet')).toBeInTheDocument();
    unmount();
    mockFetch((m, url) => {
      if (url.startsWith('/api/notification-log/summary')) return { status: 200, body: SUMMARY };
      if (url.startsWith('/api/notification-log'))
        return ANY_PROBE.test(url)
          ? { status: 200, body: { items: [ROWS[0]], total: 9, page: 1, page_size: 1 } }
          : { status: 200, body: { items: [], total: 0, page: 1, page_size: 50 } };
      return authRoutes(m, url);
    });
    render(
      <Shell url="/notifications?tab=log&log_q=zzz">
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    expect(await screen.findByTestId('sendlog-empty-filter')).toBeInTheDocument();
  });

  it('a viewer (403) does not see the section', async () => {
    mockFetch((m, url) =>
      url.startsWith('/api/notification-log')
        ? { status: 403, body: { error: { code: 'forbidden', message: 'no', details: null } } }
        : authRoutes(m, url),
    );
    const { container } = render(
      <Shell>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    await waitFor(() => expect(container.querySelector('[data-testid="send-log"]')).toBeNull());
  });

  it('live: a notification_log.created message refetches the list (newest rows in view)', async () => {
    const calls = mockFetch(logRoutes(ROWS));
    const { socket, emit } = mkSocket();
    render(
      <Shell socket={socket}>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    await screen.findAllByTestId('sendlog-row');
    const before = calls.filter((c) => c.url.includes('page_size=50')).length;
    emit({
      type: 'notification_log.created',
      ts: '',
      data: { count: 1, outcomes: { sent: 1 }, channel_ids: [3], latest: '' },
    });
    await waitFor(() =>
      expect(calls.filter((c) => c.url.includes('page_size=50')).length).toBeGreaterThan(before),
    );
  });

  it('Hebrew: reason, outcome and stage in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(logRoutes(ROWS));
    render(
      <Shell>
        <SendLogSection channels={[]} rules={[]} />
      </Shell>,
    );
    const rows = await screen.findAllByTestId('sendlog-row');
    expect(within(rows[2]).getByTestId('sendlog-outcome')).toHaveTextContent('לא נשלחה');
    expect(within(rows[2]).getByTestId('sendlog-details')).toHaveTextContent('התקלה אושרה');
    expect(within(rows[0]).getByTestId('sendlog-what')).toHaveTextContent('תקלה: תקין ← תקלה');
  });
});

// --- the page tabs and the old settings link -----------------------------------------------

function Where() {
  const l = useLocation();
  return <div data-testid="where">{l.pathname + l.search}</div>;
}

describe('[1.8.0] notifications page tabs', () => {
  const pageRoutes = (m: string, url: string) => {
    if (url.startsWith('/api/notification-channels'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (url.startsWith('/api/alert-rules'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 100 } };
    return logRoutes([])(m, url);
  };

  it('four tabs; Channels by default; a click puts the tab in the URL; arrow keys move', async () => {
    mockFetch(pageRoutes);
    render(
      <Wrap auth>
        <NotificationsPage />
        <Where />
      </Wrap>,
    );
    const tabs = await screen.findAllByRole('tab');
    expect(tabs.map((x) => x.textContent)).toEqual(['Channels', 'Rules', 'Grouping', 'Send log']);
    expect(screen.getByRole('tab', { name: 'Channels' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', 'nt-tab-channels');
    fireEvent.click(screen.getByRole('tab', { name: 'Send log' }));
    expect(screen.getByTestId('where')).toHaveTextContent('/?tab=log');
    expect(await screen.findByTestId('send-log')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('tablist'), { key: 'Home' });
    expect(screen.getByTestId('where')).toHaveTextContent('/?tab=channels');
  });

  it('/settings?tab=alerts goes to the Grouping tab of the notifications page', async () => {
    mockFetch(pageRoutes);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/settings?tab=alerts']}>
          <Routes>
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/notifications" element={<Where />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId('where')).toHaveTextContent('/notifications?tab=grouping');
  });
});

// --- rule dialog hints and the backup failure line -----------------------------------------

describe('[1.8.0] config backup: statuses and failures', () => {
  it('a Configuration backup scope with Down + Up misses Warning only', () => {
    expect(missedStatuses(['config_backup'], ['down', 'up'])).toEqual([
      { type: 'config_backup', status: 'warning' },
    ]);
    expect(missedStatuses(['config_backup'], ['down', 'warning', 'up'])).toEqual([]);
    expect(missedStatuses(['ping'], ['up'])).toEqual([]);
  });

  it('[backup-report] the run-report setting is searchable, labelled and explained in en and he', () => {
    const e = settingsEntries().find((x) => x.labelKey === 'settings3.config_backup_run_report');
    expect(e?.tab).toBe('backup');
    for (const d of [en, he] as unknown as { settings3: Record<string, string> }[]) {
      expect(d.settings3.config_backup_run_report).toBeTruthy();
      expect(d.settings3.config_backup_run_reportHint).toBeTruthy();
    }
    expect(t('sendLog.stage.backup_run_report')).toBe('Backup run report');
    expect(reasonText(t, 'in_backup_run_report')).toBe("Included in its backup run's report");
  });

  it('threshold 1 (the 1.8.0 default): the alert comes on the first failure, no "after" line', () => {
    expect(backupFailuresText(t, 1, 1)).toBe('1 failed attempt in a row');
    expect(t('ruleTypeHint.backup', { count: 1 })).toMatch(
      /^Configuration backup changes to Warning on the first failed attempt/,
    );
    expect(t('ruleTypeHint.backup', { count: 3 })).toMatch(/after 3 failed attempts in a row/);
  });

  it('the failure line says when the alert comes; plurals in en and he', async () => {
    expect(backupFailuresText(t, 1, 2)).toBe(
      '1 failed attempt; an alert is raised after 2 in a row',
    );
    expect(backupFailuresText(t, 1, 1)).toBe('1 failed attempt in a row');
    expect(backupFailuresText(t, 3, 2)).toBe('3 failed attempts in a row');
    expect(backupFailuresText(t, 3, null)).toBe('3 failed attempts in a row');
    await i18n.changeLanguage('he');
    const th = i18n.t.bind(i18n) as TFunction;
    expect(backupFailuresText(th, 1, 2)).toBe('ניסיון כושל אחד; התראה תופק אחרי 2 ברצף');
    expect(backupFailuresText(th, 2, 2)).toBe('2 ניסיונות כושלים ברצף');
  });
});

// --- [backup-report] run report rows, the held reason, the backups page filter from the URL ------

describe('[backup-report] one report per backup run', () => {
  it('a run report row lists the devices and the reasons with counts', async () => {
    mockFetch((m, url) => {
      if (url.startsWith('/api/tree'))
        return {
          status: 200,
          body: {
            groups: [
              {
                id: 1, name: 'Lab', parent_id: null, status: 'up', status_counts: {}, children: [],
                devices: [{ id: 7, name: 'core-sw', host: '10.0.0.7', enabled: true, status: 'warning', status_counts: {}, in_maintenance: false, parent_device_id: null, sensors: [] }],
              },
            ],
          },
        }; // prettier-ignore
      return authRoutes(m, url);
    });
    const r = row({
      id: 9,
      stage: 'backup_run_report',
      sensor: null,
      device: null,
      old_status: null,
      new_status: 'warning',
      detail: { run_id: 12, device_count: 2, attempted: 5, device_ids: [7, 8], sensor_ids: [70, 80], reasons: { auth_failed: 1, connect_timeout: 1 } },
    }); // prettier-ignore
    render(
      <Shell>
        <SendLogDetails r={r} />
      </Shell>,
    );
    expect(screen.getByTestId('sendlog-run-count')).toHaveTextContent('2 of 5 in the run');
    const devices = screen.getByTestId('sendlog-run-devices');
    await waitFor(() => expect(devices).toHaveTextContent('core-sw'));
    expect(devices).toHaveTextContent('#8'); // not in the tree (any more): its id
    const reasons = screen.getByTestId('sendlog-run-reasons');
    expect(reasons).toHaveTextContent('Authentication failed (1)');
    expect(reasons).toHaveTextContent('No answer from the device (1)');
    expect(whatText(t, r)).toBe('Backup run report: Warning');
  });

  it('a held notification waiting for its backup run reads in plain words', () => {
    expect(t('pending.reason.backup_run')).toBe('waiting for the backup run to finish');
    expect(
      groupingEventText(t, {
        kind: 'notification_held',
        hold_reason: 'backup_run',
        hold_until: null,
        message: '',
      } as never),
    ).toBe('Notification held: waiting for the backup run to finish (one report per run), due —');
  });

  it('/config-backups?result=failed asks for the failed devices', async () => {
    const calls = mockFetch((m, url) => {
      if (url.startsWith('/api/settings/public'))
        return { status: 200, body: { default_language: 'en', features: { config_backup: true } } };
      if (url.startsWith('/api/config-backups/status'))
        return { status: 200, body: { running: false, driver_errors: [] } };
      if (url.startsWith('/api/config-backups'))
        return { status: 200, body: { items: [], total: 0, page: 1, page_size: 50 } };
      return authRoutes(m, url);
    });
    render(
      <Shell url="/config-backups?result=failed">
        <AuthProvider>
          <ConfigBackupsPage />
        </AuthProvider>
      </Shell>,
    );
    await waitFor(() => expect(calls.some((c) => /[?&]result=failed/.test(c.url))).toBe(true));
  });
});

describe('[1.11 stage I] Settings → AWS became Settings → Cloud', () => {
  it('/settings?tab=aws goes to /settings?tab=cloud (the only redirect of the cloud layer)', async () => {
    mockFetch((m, url) => logRoutes([])(m, url));
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const WhereSettings = () => {
      const loc = useLocation();
      return <div data-testid="where-settings">{loc.pathname + loc.search}</div>;
    };
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/settings?tab=aws']}>
          <Routes>
            <Route
              path="/settings"
              element={
                <>
                  <WhereSettings />
                  <SettingsPage />
                </>
              }
            />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId('where-settings')).toHaveTextContent('/settings?tab=cloud'),
    );
  });
});
