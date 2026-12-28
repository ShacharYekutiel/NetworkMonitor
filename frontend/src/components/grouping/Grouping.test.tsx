// [grouping] Components of release 1.8.0: the override control (four keys, effective value and
// source), the device card, the incident detail (roles, joins until, admin-only acknowledge), the
// /ack page incident variant, the pending line (live countdown, language switch), the rule form
// sentence, the settings card and the live cache.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryObserver } from '@tanstack/react-query';
import i18n from '../../i18n';
import type {
  DeviceIncident,
  DeviceIncidentMember,
  EffectiveAlertGrouping,
  NmEvent,
  PendingNotification,
  Sensor,
  Settings,
  Tree,
} from '../../api/types';
import { qk } from '../../api/endpoints';
import { adminUser, authRoutes, mkSensor, mockFetch, Wrap } from '../../test/v13';
import { GroupingCard, GroupingOverrideFields } from './GroupingOverride';
import { DeviceIncidentDetail } from './DeviceIncidentDetail';
import { RuleGroupingField } from './RuleGrouping';
import { PendingLine, PendingNotificationsCard } from '../alerts/PendingNotification';
import { AlertGroupingCard } from '../settings/AlertGroupingSettings';
import { EventRows } from '../EventList';
import { SensorTable } from '../SensorTable';
import { AckPage } from '../../pages/AckPage';
import { ThemeProvider } from '../../hooks/theme';
import { groupingFormFrom } from '../../lib/groupingOverride';
import { applyLiveMessage, InvalidationBatcher } from '../../lib/liveCache';
import { expectEveryFieldHasHelp, HelpOn } from '../../test/help';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const glob = <T,>(value: T) => ({
  value,
  source: 'global' as const,
  source_id: null,
  source_name: null,
});
const EFF: EffectiveAlertGrouping = {
  grouping: glob(true),
  min_sensors: { value: 2, source: 'group', source_id: 4, source_name: 'Lab' },
  window_s: { value: 10, source: 'device', source_id: 9, source_name: 'core-sw' },
  join_max_age_h: glob(24),
  too_few_sensors: false,
  effective: true,
};

describe('[grouping] override control', () => {
  it('shows each key with its effective value and where it is inherited from', () => {
    render(
      <Wrap>
        <GroupingOverrideFields
          value={groupingFormFrom({
            grouping: 'inherit',
            min_sensors: null,
            window_s: 10,
            join_max_age_h: null,
          })}
          onChange={() => undefined}
          level="device"
          selfId={9}
          effective={EFF}
        />
      </Wrap>,
    );
    const box = screen.getByTestId('grouping-override');
    // acceptance test 8: "Minimum sensors: 2 (inherited from <group>)"
    expect(box.textContent).toContain('inherited from ⁨Lab⁩ (2)');
    expect(box.textContent).toContain('inherited from Settings (On)');
    expect(box.textContent).toContain('set here (10 s)');
    expect(box.textContent).toContain('inherited from Settings (24 hours)');
    const min = screen.getByTestId('grouping-override-min-sensors') as HTMLInputElement;
    expect(min.placeholder).toBe('Inherit (2)');
    expect((screen.getByTestId('grouping-override-window-s') as HTMLInputElement).value).toBe('10');
    // Inherit / On / Off
    const mode = screen.getByTestId('grouping-override-mode') as HTMLSelectElement;
    expect([...mode.options].map((o) => o.value)).toEqual(['inherit', 'on', 'off']);
  });

  it('reports a value out of range and the "too few sensors" state', () => {
    const onChange = vi.fn();
    render(
      <Wrap>
        <GroupingOverrideFields
          value={{ grouping: 'on', min_sensors: '1', window_s: '', join_max_age_h: '' }}
          onChange={onChange}
          level="device"
          selfId={9}
          effective={{ ...EFF, too_few_sensors: true, effective: false }}
        />
      </Wrap>,
    );
    expect(screen.getByText('2–50, or empty to inherit.')).toBeTruthy();
    expect(screen.getByTestId('grouping-override-too-few').textContent).toBe(
      'Not grouped: fewer than 2 enabled sensors',
    );
    fireEvent.change(screen.getByTestId('grouping-override-mode'), { target: { value: 'off' } });
    expect(onChange).toHaveBeenCalledWith(expect.objectContaining({ grouping: 'off' }));
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    render(
      <Wrap>
        <GroupingOverrideFields
          value={groupingFormFrom(null)}
          onChange={() => undefined}
          level="device"
          selfId={9}
          effective={EFF}
        />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-override').textContent).toContain('בירושה מ-⁨Lab⁩ (2)');
  });
});

describe('[grouping] device / group card', () => {
  // [rel-1.8.0] a device that overrides nothing: one line, expandable, nothing stored
  const INHERITED: EffectiveAlertGrouping = {
    grouping: glob(true),
    min_sensors: { value: 2, source: 'group', source_id: 4, source_name: 'Lab' },
    window_s: glob(30),
    join_max_age_h: { value: 12, source: 'group', source_id: 4, source_name: 'Lab' },
    too_few_sensors: false,
    effective: true,
  };

  it('device inheriting everything: collapsed to the state and its source, expands to every row', () => {
    const setItem = vi.spyOn(Storage.prototype, 'setItem');
    render(
      <Wrap>
        <GroupingCard effective={INHERITED} level="device" selfId={9} onEdit={() => undefined} />
      </Wrap>,
    );
    const card = screen.getByTestId('grouping-card');
    expect(card.getAttribute('data-collapsed')).toBe('true');
    expect(screen.getByTestId('grouping-card-summary').textContent).toBe(
      'Alerts of this device are grouped · inherited from group “⁨Lab⁩” and Notifications › Grouping',
    );
    expect(screen.queryByTestId('grouping-card-min_sensors')).toBeNull();
    expect(screen.getByTestId('grouping-card-edit')).toBeTruthy();
    const expand = screen.getByTestId('grouping-card-expand');
    expect(expand.getAttribute('aria-expanded')).toBe('false');
    expect(expand.textContent).toBe('Show all options');
    expect(expand.getAttribute('aria-controls')).toBe(card.id);
    fireEvent.click(expand);
    // every option, with its value and source, as for a device with overrides
    for (const k of ['grouping', 'min_sensors', 'window_s', 'join_max_age_h']) {
      expect(screen.getByTestId(`grouping-card-${k}`)).toBeTruthy();
    }
    expect(screen.getByTestId('grouping-card-min_sensors').textContent).toContain(
      'from group “⁨Lab⁩”',
    );
    expect(screen.getByTestId('grouping-card').textContent).toContain(
      'The first message about this device waits 30 s',
    );
    const hide = screen.getByTestId('grouping-card-expand');
    expect(hide.getAttribute('aria-expanded')).toBe('true');
    expect(hide.textContent).toBe('Hide options');
    fireEvent.click(hide);
    expect(screen.getByTestId('grouping-card').getAttribute('data-collapsed')).toBe('true');
    expect(setItem).not.toHaveBeenCalled(); // the open / closed state is not a preference
    setItem.mockRestore();
  });

  it('collapsed line: only Settings, not grouped, Hebrew', async () => {
    const all: EffectiveAlertGrouping = {
      grouping: glob(false),
      min_sensors: glob(3),
      window_s: glob(30),
      join_max_age_h: glob(24),
      too_few_sensors: false,
      effective: false,
    };
    const { unmount } = render(
      <Wrap>
        <GroupingCard effective={all} level="device" selfId={9} />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-card-summary').textContent).toBe(
      'Not grouped: one message per sensor · inherited from Notifications › Grouping',
    );
    expect(screen.queryByTestId('grouping-card-edit')).toBeNull(); // viewer
    unmount();
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    render(
      <Wrap>
        <GroupingCard effective={INHERITED} level="device" selfId={9} />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-card-summary').textContent).toBe(
      'התראות ההתקן מקובצות · בירושה מהקבוצה „⁨Lab⁩” והתראות › קיבוץ',
    );
    expect(screen.getByTestId('grouping-card-expand').textContent).toBe('הצגת כל האפשרויות');
  });

  it('a device with an own value is shown in full, without the collapse control', () => {
    render(
      <Wrap>
        <GroupingCard
          effective={{
            ...INHERITED,
            window_s: { value: 0, source: 'device', source_id: 9, source_name: 'sw' },
          }}
          level="device"
          selfId={9}
        />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-card').getAttribute('data-collapsed')).toBeNull();
    expect(screen.getByTestId('grouping-card-window_s')).toBeTruthy();
    expect(screen.queryByTestId('grouping-card-expand')).toBeNull();
  });

  it('device: grouped, with the cost of the window, and the source of each value', () => {
    render(
      <Wrap>
        <GroupingCard effective={EFF} level="device" selfId={9} onEdit={() => undefined} />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-card-status').textContent).toBe(
      'Alerts of this device are grouped',
    );
    expect(screen.getByTestId('grouping-card').textContent).toContain(
      'The first message about this device waits 10 s after the rule',
    );
    expect(screen.getByTestId('grouping-card-min_sensors').textContent).toContain(
      'from group “⁨Lab⁩”',
    );
    expect(screen.getByTestId('grouping-card-edit')).toBeTruthy();
  });

  it('device: too few sensors / off; group: nothing while all is global', () => {
    const { unmount } = render(
      <Wrap>
        <GroupingCard
          effective={{ ...EFF, too_few_sensors: true, effective: false }}
          level="device"
        />
      </Wrap>,
    );
    expect(screen.getByTestId('grouping-card-status').textContent).toBe(
      'Not grouped: fewer than 2 enabled sensors',
    );
    unmount();
    const all: EffectiveAlertGrouping = {
      grouping: glob(true),
      min_sensors: glob(3),
      window_s: glob(30),
      join_max_age_h: glob(24),
      too_few_sensors: false,
      effective: true,
    };
    const { container } = render(
      <Wrap>
        <GroupingCard effective={all} level="group" selfId={4} />
      </Wrap>,
    );
    expect(container.querySelector('[data-testid="grouping-card"]')).toBeNull();
  });
});

const T0 = '2026-11-25T10:00:00Z';
function mem(extra: Partial<DeviceIncidentMember>): DeviceIncidentMember {
  return {
    sensor_id: 7,
    sensor_name: 'Ping',
    sensor_type: 'ping',
    exists: true,
    role: 'grouped',
    status: 'down',
    problem_status: 'down',
    joined_at: T0,
    problem_since: T0,
    event_id: 991,
    recovered_at: null,
    handed_over_to: null,
    incident_channel_ids: [1],
    acknowledged: false,
    acked_via_incident: false,
    severity: null,
    ...extra,
  };
}
function incident(extra: Partial<DeviceIncident> = {}): DeviceIncident {
  return {
    id: 12,
    device_id: 3,
    device_name: 'core-sw',
    group_id: 1,
    group_name: 'Default',
    state: 'notified',
    active: true,
    accepting: true,
    joins_until: '2026-11-26T10:00:00Z',
    kind: 'probably_down',
    close_reason: null,
    min_sensors: 3,
    window_s: 30,
    join_max_age_h: 24,
    opened_at: T0,
    decide_at: null,
    notified_at: '2026-11-25T10:00:30Z',
    update_sent_at: null,
    partial_sent_at: null,
    closed_at: null,
    problem_since: T0,
    member_count: 3,
    failing_count: 3,
    recovered_count: 0,
    acknowledgement: null,
    severity: null,
    notified_channel_ids: [1],
    members: [
      mem({ sensor_id: 7, sensor_name: 'Ping' }),
      mem({
        sensor_id: 9,
        sensor_name: 'Port1',
        role: 'joined',
        joined_at: '2026-11-25T10:00:50Z',
      }),
      mem({ sensor_id: 12, sensor_name: 'HTTP', role: 'left', exists: false, status: null }),
      mem({ sensor_id: 13, sensor_name: 'TCP', handed_over_to: 14, recovered_at: T0 }),
    ],
    messages: [
      {
        id: 5122,
        time: '2026-11-25T10:00:30Z',
        kind: 'notification_sent',
        sensor_id: null,
        device_id: 3,
        group_id: 1,
        sensor_name: null,
        device_name: 'core-sw',
        old_status: null,
        new_status: 'down',
        message: 'Sent DEVICE PROBABLY DOWN (incident #12, 3 sensors) to Ops mail',
        in_maintenance: false,
        incident_id: 12,
      },
    ],
    ...extra,
  };
}

const viewerRoutes = (method: string, url: string) => {
  if (method === 'GET' && url.startsWith('/api/setup/status'))
    return { status: 200, body: { setup_required: false } };
  if (method === 'GET' && url.startsWith('/api/auth/me'))
    return { status: 200, body: { user: { ...adminUser, username: 'v', role: 'viewer' } } };
  return undefined;
};

describe('[grouping] device incident detail', () => {
  it('lists members with their roles, joins-until and the messages; admins acknowledge', async () => {
    const calls = mockFetch((m, u, b) => {
      if (m === 'POST' && u.startsWith('/api/device-incidents/12/acknowledge'))
        return {
          status: 200,
          body: incident({
            acknowledgement: {
              by: 'admin',
              at: T0,
              comment: (b as { comment?: string }).comment ?? '',
            },
          }),
        };
      if (u.startsWith('/api/notification-channels'))
        return {
          status: 200,
          body: { items: [{ id: 1, name: 'Ops mail' }], total: 1, page: 1, page_size: 1000 },
        };
      return authRoutes(m, u);
    });
    render(
      <Wrap auth>
        <DeviceIncidentDetail incident={incident()} />
      </Wrap>,
    );
    const ack = await screen.findByTestId('incident-ack');
    const roles = screen.getAllByTestId('member-role').map((x) => x.getAttribute('data-role'));
    expect(roles).toEqual(['grouped', 'grouped', 'joined', 'left']);
    expect(screen.getByText('Joined silently')).toBeTruthy();
    expect(screen.getByText('moved to incident #14')).toBeTruthy();
    expect(screen.getByTestId('incident-joins').textContent).toMatch(/^join silently until /);
    expect(screen.getByTestId('incident-messages-sent').textContent).toBe('1 message sent');
    expect(await screen.findByText('Ops mail')).toBeTruthy();
    fireEvent.click(ack);
    const dlg = await screen.findByTestId('incident-ack-dialog');
    fireEvent.change(within(dlg).getByTestId('incident-ack-comment'), {
      target: { value: 'Power work' },
    });
    fireEvent.click(within(dlg).getByTestId('incident-ack-confirm'));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.url.includes('/acknowledge'))).toBe(true),
    );
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ comment: 'Power work' });
  });

  it('viewers see the same page without acknowledge buttons', async () => {
    mockFetch(viewerRoutes);
    render(
      <Wrap auth>
        <DeviceIncidentDetail
          incident={incident({
            accepting: false,
            acknowledgement: { by: 'a', at: T0, comment: '' },
          })}
        />
      </Wrap>,
    );
    await screen.findByTestId('incident-members');
    await waitFor(() =>
      expect(screen.getByTestId('incident-joins').textContent).toBe(
        'no longer accepts new sensors',
      ),
    );
    expect(screen.queryByTestId('incident-ack')).toBeNull();
    expect(screen.queryByTestId('incident-unack')).toBeNull();
    // a viewer may not list channels: only the count
    expect(screen.getByText('1 channel')).toBeTruthy();
  });

  it('collecting: the held sensors and the decision time', async () => {
    mockFetch(authRoutes);
    render(
      <Wrap auth>
        <DeviceIncidentDetail
          incident={incident({
            state: 'growing',
            kind: null,
            member_count: 0,
            failing_count: 0,
            notified_at: null,
            decide_at: '2099-01-01T00:00:00Z',
            members: [
              mem({ role: 'held' }),
              mem({ sensor_id: 8, role: 'held' }),
              mem({ sensor_id: 9, role: 'held' }),
            ],
          })}
        />
      </Wrap>,
    );
    expect((await screen.findByTestId('incident-counts')).textContent).toBe(
      '3 sensors held for the decision',
    );
    expect(screen.getByTestId('incident-state').textContent).toBe('Collecting, threshold reached');
    expect(screen.getByTestId('incident-kind').textContent).toBe('Not decided yet');
    expect(screen.getByTestId('incident-decide')).toBeTruthy();
  });
});

describe('[grouping] /ack page, incident token', () => {
  const TOKEN = 'a1.' + 'A'.repeat(38);
  const resolve = (can: boolean) => ({
    kind: 'device_incident',
    sensor: null,
    device_incident: incident(),
    device_name: 'core-sw',
    problem_since: T0,
    event_id: 12,
    active: true,
    acknowledgement: null,
    can_acknowledge: can,
  });

  it('shows the device, its members and Acknowledge (admins)', async () => {
    window.location.hash = `#${TOKEN}`;
    const calls = mockFetch((m, u) => {
      if (u.startsWith('/api/chat-ack/resolve')) return { status: 200, body: resolve(true) };
      if (u.startsWith('/api/chat-ack/acknowledge'))
        return {
          status: 200,
          body: incident({ acknowledgement: { by: 'admin', at: T0, comment: '' } }),
        };
      return authRoutes(m, u);
    });
    render(
      <Wrap auth>
        <ThemeProvider>
          <AckPage />
        </ThemeProvider>
      </Wrap>,
    );
    const box = await screen.findByTestId('ack-incident');
    expect(box.textContent).toContain('core-sw');
    expect(box.textContent).toContain('Device incident #12');
    expect(
      within(screen.getByTestId('ack-incident-members')).getAllByRole('listitem'),
    ).toHaveLength(3);
    fireEvent.click(screen.getByRole('button', { name: 'Acknowledge' }));
    await screen.findByText('Acknowledged.');
    expect(calls.find((c) => c.url.startsWith('/api/chat-ack/acknowledge'))?.body).toEqual({
      token: TOKEN,
      comment: '',
    });
  });

  it('read-only for viewers (can_acknowledge false)', async () => {
    window.location.hash = `#${TOKEN}`;
    mockFetch((m, u) => {
      if (u.startsWith('/api/chat-ack/resolve')) return { status: 200, body: resolve(false) };
      return viewerRoutes(m, u);
    });
    render(
      <Wrap auth>
        <ThemeProvider>
          <AckPage />
        </ThemeProvider>
      </Wrap>,
    );
    await screen.findByTestId('ack-incident');
    expect(screen.getByText('Only administrators can acknowledge.')).toBeTruthy();
    expect(screen.queryByTestId('ack-form')).toBeNull();
  });
});

const NOW = Date.parse('2026-11-25T10:00:00Z');
const PN: PendingNotification = {
  reason: 'rule_delay',
  since: '2026-11-25T09:59:45Z',
  until: '2026-11-25T10:00:45Z',
  until_exact: true,
  next: 'grouping_window',
  expected_send_at: '2026-11-25T10:01:15Z',
  rules: [{ id: 2, name: 'All down' }],
  incident_id: null,
  maintenance_window: null,
};

describe('[grouping] pending notification', () => {
  it('counts down every second and follows a language switch', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    vi.setSystemTime(NOW);
    render(
      <Wrap>
        <PendingLine pending={PN} />
      </Wrap>,
    );
    const line = screen.getByTestId('pending-notification');
    expect(line.textContent).toBe(
      'Notification held (rule delay) — will be sent in 75 s (including a 30 s collection window)',
    );
    expect(line.getAttribute('data-reason')).toBe('rule_delay');
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(line.textContent).toContain('will be sent in 70 s');
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(screen.getByTestId('pending-notification').textContent).toBe(
      'ההודעה מושהית (השהיית הכלל) — תישלח בעוד 70 שניות (כולל חלון איסוף של 30 שניות)',
    );
  });

  it('sensor rows show it next to a sensor in a problem only', () => {
    const rows: Sensor[] = [
      mkSensor(1, 'HTTP', { status: 'down', pending_notification: PN, device_incident_id: 12 }),
      mkSensor(2, 'Ping', { status: 'up', pending_notification: PN }),
    ];
    render(
      <Wrap>
        <SensorTable sensors={rows} />
      </Wrap>,
    );
    expect(screen.getAllByTestId('pending-notification')).toHaveLength(1);
    expect(screen.getByTestId('sensor-incident-icon').getAttribute('href')).toBe(
      '/device-incidents/12',
    );
  });

  it('the sensor page lists every held rule', () => {
    render(
      <Wrap>
        <PendingNotificationsCard
          items={[
            { ...PN, rule_id: 2, rule_name: 'All down' },
            {
              ...PN,
              reason: 'maintenance',
              next: 'send',
              until: null,
              until_exact: false,
              expected_send_at: null,
              maintenance_window: { id: 4, name: 'Night works' },
              rule_id: 3,
              rule_name: 'Ops',
            },
          ]}
        />
      </Wrap>,
    );
    const box = screen.getByTestId('pending-notifications');
    expect(box.textContent).toContain('All down');
    expect(box.textContent).toContain('Night works');
    expect(box.textContent).toContain('until the maintenance window ends');
    expect(box.textContent).toContain('collection window, then sent');
  });
});

describe('[grouping] event-log lines', () => {
  it('builds held / grouped lines from the columns, in the UI language', async () => {
    const evs: NmEvent[] = [
      {
        id: 1,
        time: T0,
        kind: 'alert_grouped',
        sensor_id: 9,
        device_id: 3,
        group_id: 1,
        sensor_name: 'Port1',
        device_name: 'core-sw',
        old_status: null,
        new_status: 'down',
        message: 'Grouped into device incident #12: no separate notification (rule "All down")',
        in_maintenance: false,
        incident_id: 12,
      },
    ];
    render(
      <Wrap>
        <EventRows events={evs} />
      </Wrap>,
    );
    expect(
      screen.getByText(/Grouped into device incident #12: no separate notification/),
    ).toBeTruthy();
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(screen.getByText(/צורף לאירוע התקן #12: ללא הודעה נפרדת/)).toBeTruthy();
  });
});

describe('[grouping] rule form and settings', () => {
  const settings = {
    alert_grouping_enabled: true,
    alert_grouping_min_sensors: 3,
    alert_grouping_window_s: 30,
    alert_grouping_join_max_age_h: 24,
    alert_grouping_mode: 'wait',
    alert_hold_events_enabled: true,
  };

  it('rule form: Default (global: Wait) / Wait / Immediate and the computed sentence', async () => {
    mockFetch((_m, u) =>
      u.startsWith('/api/settings') ? { status: 200, body: settings } : undefined,
    );
    const onChange = vi.fn();
    render(
      <Wrap>
        <RuleGroupingField value={null} onChange={onChange} delayS={60} />
      </Wrap>,
    );
    await waitFor(() =>
      expect(screen.getByTestId('rule-grouping-sentence').textContent).toContain(
        'First message about a device: after 90 s (delay 60 s + window 30 s)',
      ),
    );
    const sel = screen.getByTestId('rule-grouping-mode') as HTMLSelectElement;
    expect([...sel.options].map((o) => o.textContent)).toEqual([
      'Default (global: Wait)',
      'Wait',
      'Immediate',
    ]);
    fireEvent.change(sel, { target: { value: 'immediate' } });
    expect(onChange).toHaveBeenCalledWith('immediate');
    fireEvent.change(sel, { target: { value: '' } });
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it('settings card: ON by default, 3 / 30 / 24 / Wait / held events, and saves the six keys', async () => {
    const calls = mockFetch((m, u, b) =>
      m === 'PUT' && u.startsWith('/api/settings') ? { status: 200, body: b } : undefined,
    );
    // an upgraded install: no grouping keys stored yet → the code defaults
    render(
      <Wrap>
        <AlertGroupingCard settings={{} as Settings} />
      </Wrap>,
    );
    const box = screen.getByTestId('alert-grouping-settings');
    expect(
      within(screen.getByTestId('alert-grouping-enabled')).getByRole('checkbox'),
    ).toBeChecked();
    expect((screen.getByTestId('alert-grouping-min-sensors') as HTMLInputElement).value).toBe('3');
    expect((screen.getByTestId('alert-grouping-window') as HTMLInputElement).value).toBe('30');
    expect((screen.getByTestId('alert-grouping-join-max-age') as HTMLInputElement).value).toBe(
      '24',
    );
    expect(within(screen.getByTestId('alert-hold-events')).getByRole('checkbox')).toBeChecked();
    expect(box.textContent).toContain('also when only one sensor fails');
    expect(screen.getByTestId('alert-grouping-upgrade-notice').textContent).toContain(
      'Since 1.8.0 alerts are grouped per device by default',
    );
    // W = 0 is allowed and explained
    fireEvent.change(screen.getByTestId('alert-grouping-window'), { target: { value: '0' } });
    expect(box.textContent).toContain('A window of 0 sends at once');
    fireEvent.click(screen.getByTestId('alert-grouping-save'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    // [1.9] only the changed key (the others keep the stored / default value)
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      alert_grouping_window_s: 0,
    });
  });
});

describe('[grouping] live updates', () => {
  it('sensor.pending patches the sensor everywhere; device_incident.updated refetches', () => {
    const qc = new QueryClient();
    const batch = new InvalidationBatcher(qc, 0);
    const add = vi.spyOn(batch, 'add');
    const s = mkSensor(9, 'Port1', { status: 'down', device_id: 3 });
    qc.setQueryData(qk.sensor(9), {
      ...s,
      pending_notifications: [{ ...PN, rule_id: 2, rule_name: 'x' }],
    });
    qc.setQueryData(qk.sensors({ device_id: 3 }), {
      items: [s],
      total: 1,
      page: 1,
      page_size: 1000,
    });
    const tree: Tree = {
      groups: [
        {
          id: 1,
          name: 'Default',
          parent_id: null,
          status: 'down',
          status_counts: {
            up: 0,
            warning: 0,
            down: 1,
            paused: 0,
            unknown: 0,
            unreachable: 0,
          } as never,
          children: [],
          devices: [
            {
              id: 3,
              name: 'core-sw',
              host: '10.0.0.2',
              enabled: true,
              status: 'down',
              status_counts: {} as never,
              in_maintenance: false,
              parent_device_id: null,
              sensors: [
                {
                  id: 9,
                  name: 'Port1',
                  type: 'ping',
                  enabled: true,
                  status: 'down',
                  status_message: '',
                  primary_channel: 'rtt',
                  primary_value: null,
                  primary_unit: 'ms',
                  last_check_at: null,
                  acknowledged: false,
                },
              ],
            },
          ],
        },
      ],
    };
    qc.setQueryData(qk.tree, tree);
    applyLiveMessage(
      qc,
      { type: 'sensor.pending', ts: T0, data: { id: 9, device_id: 3, pending_notification: PN } },
      batch,
    );
    expect(qc.getQueryData<Sensor>(qk.sensor(9))?.pending_notification).toEqual(PN);
    expect(
      qc.getQueryData<{ items: Sensor[] }>(qk.sensors({ device_id: 3 }))?.items[0]
        .pending_notification,
    ).toEqual(PN);
    expect(
      qc.getQueryData<Tree>(qk.tree)?.groups[0].devices[0].sensors[0].pending_notification,
    ).toEqual(PN);
    applyLiveMessage(
      qc,
      { type: 'sensor.pending', ts: T0, data: { id: 9, device_id: 3, pending_notification: null } },
      batch,
    );
    const after = qc.getQueryData<Sensor>(qk.sensor(9));
    expect(after?.pending_notification).toBeNull();
    expect(after?.pending_notifications).toEqual([]);
    add.mockClear();
    applyLiveMessage(qc, { type: 'device_incident.updated', ts: T0, data: incident() }, batch);
    const keys = add.mock.calls.map((c) => JSON.stringify(c[0]));
    for (const k of [
      ['device-incidents'],
      ['device-incident', 12],
      ['device', 3],
      ['tree'],
      ['sensors'],
    ])
      expect(keys).toContain(JSON.stringify(k));
    batch.dispose();
  });

  it('a sensors request answered before the hold began does not leave the line hidden (E2E 106 #34)', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const batch = new InvalidationBatcher(qc, 0);
    const s = mkSensor(9, 'TCP', { status: 'down', device_id: 3 });
    const page = (pn: PendingNotification | null) => ({
      items: [{ ...s, pending_notification: pn }],
      total: 1,
      page: 1,
      page_size: 1000,
    });
    // the server: no hold until it is committed (then the WS message follows)
    let committed = false;
    let releaseStale: () => void = () => {};
    let call = 0;
    const key = qk.sensors({ device_id: 3 });
    const obs = new QueryObserver(qc, {
      queryKey: key,
      queryFn: async () => {
        call += 1;
        if (call === 2) {
          // the refetch started by the failure, read before the commit, answered late
          await new Promise<void>((r) => (releaseStale = r));
          return page(null);
        }
        return page(committed ? PN : null);
      },
    });
    const unsub = obs.subscribe(() => {});
    await vi.waitFor(() => expect(obs.getCurrentResult().data).toBeDefined());
    void qc.invalidateQueries({ queryKey: key }); // in flight, sees no hold
    await vi.waitFor(() => expect(call).toBe(2));
    committed = true;
    applyLiveMessage(
      qc,
      { type: 'sensor.pending', ts: T0, data: { id: 9, device_id: 3, pending_notification: PN } },
      batch,
    );
    releaseStale();
    await new Promise((r) => setTimeout(r, 20));
    await vi.waitFor(() =>
      expect(qc.getQueryData<{ items: Sensor[] }>(key)?.items[0].pending_notification).toEqual(PN),
    );
    unsub();
    batch.dispose();
  });
});

describe('[help] grouping forms: every field has its (i) help', () => {
  it('settings card, group / device override and the rule field', () => {
    mockFetch(() => undefined);
    const { container } = render(
      <Wrap>
        <HelpOn>
          <AlertGroupingCard settings={{} as Settings} />
          <GroupingOverrideFields
            value={groupingFormFrom({
              grouping: 'inherit',
              min_sensors: null,
              window_s: 10,
              join_max_age_h: null,
            })}
            onChange={() => undefined}
            level="device"
            selfId={9}
            effective={EFF}
          />
          <RuleGroupingField value={null} onChange={() => undefined} delayS={60} />
        </HelpOn>
      </Wrap>,
    );
    // card: switch, N, W, A, held events (+ the mode control, a tablist); override: 4; rule: 1
    expect(expectEveryFieldHasHelp(container)).toEqual({ fields: 10, covered: 10 });
    expect(screen.getByRole('button', { name: 'Help: Default grouping mode' })).toBeTruthy();
  });
});
