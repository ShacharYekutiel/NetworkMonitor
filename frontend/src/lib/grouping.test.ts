// [grouping] Texts built from data (alert-grouping.md "UI texts"): the pending line for every
// reason and `next`, the event-log lines, the rule form sentence and the incident helpers.
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import type {
  DeviceIncident,
  DeviceIncidentMember,
  NmEvent,
  PendingNotification,
} from '../api/types';
import {
  bidiTime,
  canAcknowledgeIncident,
  coverage,
  firstMessage,
  firstMessageText,
  groupingEventText,
  includedWindowS,
  incidentStateTone,
  isCollecting,
  pendingTail,
  pendingText,
  ruleNamesOf,
  secondsText,
  sortMembers,
} from './grouping';
import { formatLogTime, formatShortTime } from './format';

const t = i18n.t.bind(i18n);
beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  await i18n.changeLanguage('en');
});

const NOW = Date.parse('2026-11-25T10:00:15Z');
const iso = (sec: number) => new Date(NOW + sec * 1000).toISOString();

function pn(extra: Partial<PendingNotification> = {}): PendingNotification {
  return {
    reason: 'rule_delay',
    since: iso(-15),
    until: iso(45),
    until_exact: true,
    next: 'send',
    expected_send_at: iso(45),
    rules: [{ id: 2, name: 'All down' }],
    incident_id: null,
    maintenance_window: null,
    ...extra,
  };
}

describe('[grouping] pending notification line', () => {
  it('rule delay followed by the collection window (the design example)', () => {
    const p = pn({ next: 'grouping_window', until: iso(45), expected_send_at: iso(75) });
    expect(includedWindowS(p)).toBe(30);
    expect(pendingText(t, p, NOW)).toBe(
      'Notification held (rule delay) — will be sent in 75 s (including a 30 s collection window)',
    );
  });

  it('every reason with a plain countdown', () => {
    const line = (reason: PendingNotification['reason']) => pendingText(t, pn({ reason }), NOW);
    expect(line('rule_delay')).toBe('Notification held (rule delay) — will be sent in 45 s');
    expect(line('dependency')).toBe(
      'Notification held (waiting for the parent device) — will be sent in 45 s',
    );
    expect(line('grouping_window')).toBe(
      'Notification held (collecting other failing sensors of this device) — will be sent in 45 s',
    );
    expect(line('maintenance')).toBe(
      'Notification held (maintenance window) — will be sent in 45 s',
    );
    expect(line('flapping')).toBe('Notification held (port flapping) — will be sent in 45 s');
  });

  it('counts down from the estimated send time and says "sending now" when it passed', () => {
    const p = pn();
    expect(pendingText(t, p, NOW + 40_000)).toBe(
      'Notification held (rule delay) — will be sent in 5 s',
    );
    expect(pendingTail(p, NOW + 45_000)).toEqual({ kind: 'overdue' });
    expect(pendingText(t, p, NOW + 50_000)).toBe('Notification held (rule delay) — sending now…');
    expect(pendingText(t, pn({ expected_send_at: iso(150) }), NOW)).toBe(
      'Notification held (rule delay) — will be sent in 2 min 30 s',
    );
  });

  it('join_incident: covered by the incident, no countdown', () => {
    const p = pn({ next: 'join_incident', expected_send_at: null, incident_id: 12 });
    expect(pendingText(t, p, NOW)).toBe(
      'Notification held (rule delay) — covered by device incident #12, no separate message',
    );
  });

  it('maintenance and flapping without an estimate', () => {
    const m = pn({ reason: 'maintenance', until: iso(3600), expected_send_at: null });
    expect(pendingText(t, m, NOW)).toBe(
      `Notification held (maintenance window) — until the maintenance window ends (${bidiTime(formatShortTime(iso(3600)))})`,
    );
    expect(
      pendingText(t, pn({ reason: 'maintenance', until: null, expected_send_at: null }), NOW),
    ).toBe('Notification held (maintenance window) — until the maintenance window ends');
    const f = pn({
      reason: 'flapping',
      until: iso(600),
      until_exact: false,
      expected_send_at: null,
    });
    expect(pendingText(t, f, NOW)).toBe(
      `Notification held (port flapping) — until the port stops flapping (at the earliest ${bidiTime(formatShortTime(iso(600)))})`,
    );
    expect(
      pendingText(t, pn({ reason: 'flapping', until: null, expected_send_at: null }), NOW),
    ).toBe('Notification held (port flapping) — until the port stops flapping');
  });

  it('Hebrew, composed in the UI language (no server text)', async () => {
    await i18n.changeLanguage('he');
    const p = pn({ next: 'grouping_window', expected_send_at: iso(75) });
    expect(pendingText(t, p, NOW)).toBe(
      'ההודעה מושהית (השהיית הכלל) — תישלח בעוד 75 שניות (כולל חלון איסוף של 30 שניות)',
    );
    expect(
      pendingText(t, pn({ next: 'join_incident', expected_send_at: null, incident_id: 12 }), NOW),
    ).toBe('ההודעה מושהית (השהיית הכלל) — מכוסה באירוע התקן #12, ללא הודעה נפרדת');
    expect(pendingText(t, pn({ expected_send_at: iso(1) }), NOW)).toBe(
      'ההודעה מושהית (השהיית הכלל) — תישלח בעוד שנייה אחת',
    );
  });
});

function ev(extra: Partial<NmEvent>): NmEvent {
  return {
    id: 1,
    time: iso(0),
    kind: 'notification_held',
    sensor_id: 9,
    device_id: 3,
    group_id: 1,
    sensor_name: 'Port1',
    device_name: 'core-sw',
    old_status: null,
    new_status: 'down',
    message: '',
    in_maintenance: false,
    incident_id: null,
    hold_reason: null,
    hold_until: null,
    cause_event_id: 993,
    ...extra,
  };
}

describe('[grouping] event-log lines', () => {
  it('reads the rule names of the English message', () => {
    expect(
      ruleNamesOf('Notification held: rule delay of 60 s (rule "All down"), due 12:01:00'),
    ).toEqual(['All down']);
    expect(ruleNamesOf('… (rules "A", "B b"), due 12:01:00')).toEqual(['A', 'B b']);
    expect(ruleNamesOf('no rules here')).toEqual([]);
  });

  it('renders every reason and alert_grouped from the columns', () => {
    const until = iso(45);
    const due = bidiTime(formatLogTime(until));
    expect(
      groupingEventText(
        t,
        ev({
          hold_reason: 'rule_delay',
          hold_until: until,
          message: 'Notification held: rule delay of 60 s (rule "All down"), due 12:01:00',
        }),
      ),
    ).toBe(`Notification held: rule delay (All down), due ${due}`);
    expect(groupingEventText(t, ev({ hold_reason: 'dependency', hold_until: until }))).toBe(
      `Notification held: waiting for the parent device to be re-checked, due ${due}`,
    );
    expect(
      groupingEventText(
        t,
        ev({ hold_reason: 'grouping_window', hold_until: until, incident_id: 12 }),
      ),
    ).toBe(
      `Notification held: collecting other failing sensors of this device (incident #12), due ${due}`,
    );
    expect(groupingEventText(t, ev({ hold_reason: 'maintenance', hold_until: until }))).toBe(
      `Notification held: device in maintenance, until ${bidiTime(formatShortTime(until))}`,
    );
    expect(groupingEventText(t, ev({ hold_reason: 'maintenance' }))).toBe(
      'Notification held: device in maintenance, until the window ends',
    );
    expect(groupingEventText(t, ev({ hold_reason: 'flapping' }))).toBe(
      'Notification held: port flapping; sent when it stops',
    );
    expect(groupingEventText(t, ev({ kind: 'alert_grouped', incident_id: 12 }))).toBe(
      'Grouped into device incident #12: no separate notification',
    );
    expect(groupingEventText(t, ev({ kind: 'status_change' }))).toBeNull();
  });

  it('follows a language switch', async () => {
    await i18n.changeLanguage('he');
    expect(groupingEventText(t, ev({ kind: 'alert_grouped', incident_id: 12 }))).toBe(
      'צורף לאירוע התקן #12: ללא הודעה נפרדת',
    );
    expect(groupingEventText(t, ev({ hold_reason: 'flapping' }))).toBe(
      'ההודעה הושהתה: ריפרוף פורט; תישלח כשייפסק',
    );
  });
});

describe('[grouping] rule form sentence', () => {
  it('Wait: delay + window (acceptance test 12)', () => {
    const f = firstMessage({ delayS: 60, mode: null, globalMode: 'wait', windowS: 30 });
    expect(f).toEqual({ kind: 'wait', delayS: 60, windowS: 30, totalS: 90 });
    expect(firstMessageText(t, f)).toBe(
      'First message about a device: after 90 s (delay 60 s + window 30 s)',
    );
  });

  it('the rule mode wins over the global one; a window of 0 never waits', () => {
    expect(
      firstMessage({ delayS: 0, mode: 'immediate', globalMode: 'wait', windowS: 30 }).kind,
    ).toBe('immediate');
    expect(firstMessage({ delayS: 0, mode: null, globalMode: 'immediate', windowS: 30 }).kind).toBe(
      'immediate',
    );
    expect(
      firstMessage({ delayS: 0, mode: 'wait', globalMode: 'immediate', windowS: 30 }).kind,
    ).toBe('wait');
    const z = firstMessage({ delayS: 60, mode: 'wait', globalMode: 'wait', windowS: 0 });
    expect(firstMessageText(t, z)).toBe(
      'Collection window 0: messages after the delay (60 s); only sensors failing at the same moment are grouped',
    );
  });

  it('durations', () => {
    expect(secondsText(t, 1)).toBe('1 s');
    expect(secondsText(t, 119)).toBe('119 s');
    expect(secondsText(t, 120)).toBe('2 min');
    expect(secondsText(t, 125)).toBe('2 min 5 s');
  });
});

function member(extra: Partial<DeviceIncidentMember>): DeviceIncidentMember {
  return {
    sensor_id: 1,
    sensor_name: 'x',
    sensor_type: 'ping',
    exists: true,
    role: 'grouped',
    status: 'down',
    problem_status: 'down',
    joined_at: iso(0),
    problem_since: iso(0),
    event_id: null,
    recovered_at: null,
    handed_over_to: null,
    incident_channel_ids: [],
    acknowledged: false,
    acked_via_incident: false,
    severity: null,
    ...extra,
  };
}

describe('[grouping] incident helpers', () => {
  it('orders members: listed by joined_at, then held, released, left', () => {
    const ms = [
      member({ sensor_id: 1, role: 'left' }),
      member({ sensor_id: 2, role: 'joined', joined_at: iso(20) }),
      member({ sensor_id: 3, role: 'held' }),
      member({ sensor_id: 4, role: 'grouped', joined_at: iso(5) }),
      member({ sensor_id: 5, role: 'released' }),
    ];
    expect(sortMembers(ms).map((m) => m.sensor_id)).toEqual([4, 2, 3, 5, 1]);
  });

  it('collecting states, tones and acknowledgeable', () => {
    expect(isCollecting('open')).toBe(true);
    expect(isCollecting('growing')).toBe(true);
    expect(isCollecting('notified')).toBe(false);
    expect(incidentStateTone('notified')).toBe('down');
    expect(incidentStateTone('recovered')).toBe('up');
    const i = { active: true, failing_count: 2, acknowledgement: null } as DeviceIncident;
    expect(canAcknowledgeIncident(i)).toBe(true);
    expect(canAcknowledgeIncident({ ...i, failing_count: 0 })).toBe(false);
    expect(canAcknowledgeIncident({ ...i, active: false })).toBe(false);
    expect(
      canAcknowledgeIncident({ ...i, acknowledgement: { by: 'a', at: iso(0), comment: '' } }),
    ).toBe(false);
  });

  it('a sensor covered by the incident or by its acknowledgement', () => {
    const ack = { by: 'jdoe', at: iso(0), comment: '' };
    expect(coverage({ device_incident_id: null, acknowledgement: null }, null)).toBe('none');
    expect(coverage({ device_incident_id: 12, acknowledgement: null }, null)).toBe('incident');
    expect(
      coverage({ device_incident_id: 12, acknowledgement: null }, { id: 12, acknowledgement: ack }),
    ).toBe('incidentAck');
    expect(
      coverage({ device_incident_id: 12, acknowledgement: ack }, { id: 12, acknowledgement: ack }),
    ).toBe('incident');
  });
});
