// [ops] lib/operations.ts: titles, counters, progress, routes, own screens, toasts, the button.
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import i18n from '../i18n';
import { ApiError } from '../api/client';
import { OPERATION_KINDS, type Operation, type OperationKind } from '../api/operations';
import {
  badgeText,
  buttonLabel,
  countersLine,
  finishText,
  isOnOwnScreen,
  KINDS,
  operationErrorMessage,
  operationTitle,
  progressPct,
  progressText,
  resultRoute,
  stoppedText,
  summaryBadge,
  toastAllowed,
  toastTone,
} from './operations';

function op(id: number, kind: OperationKind, extra: Partial<Operation> = {}): Operation {
  return {
    id,
    kind,
    origin: 'user',
    params: {},
    target: null,
    state: 'succeeded',
    progress: { done: 0, total: null, unit: null },
    counters: {},
    failures_total: 0,
    warnings: [],
    warnings_total: 0,
    failures_stored: 0,
    results_total: 0,
    results_stored: 0,
    error_code: null,
    error: null,
    result: null,
    file: null,
    cancellable: false,
    cancel_requested: false,
    rerun: false,
    created_at: '2026-12-03T08:00:00Z',
    started_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:00:05Z',
    finished_at: '2026-12-03T08:00:05Z',
    seen: false,
    dismissed: false,
    ...extra,
  };
}

const t = i18n.t.bind(i18n);
beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterAll(async () => {
  await i18n.changeLanguage('en');
});

describe('[ops] kind registry mirror', () => {
  it('covers every kind of the contract, each with a title', () => {
    expect(Object.keys(KINDS).sort()).toEqual([...OPERATION_KINDS].sort());
    for (const k of OPERATION_KINDS) {
      const title = operationTitle(t, op(1, k));
      expect(title, k).toBeTruthy();
      expect(title, k).not.toMatch(/operations\./);
    }
  });

  it('titles use params and target names, with plurals and grouped numbers', () => {
    expect(
      operationTitle(
        t,
        op(1, 'discovery.scan', { params: { profile_name: 'HQ', hosts: '10.0.0.0/24' } }),
      ),
    ).toBe('Discovery scan: HQ');
    expect(operationTitle(t, op(1, 'discovery.scan'))).toBe('Discovery scan');
    expect(operationTitle(t, op(1, 'sensors.bulk_delete', { params: { sensors: 4210 } }))).toBe(
      'Delete 4,210 sensors',
    );
    expect(operationTitle(t, op(1, 'sensors.bulk_delete', { params: { sensors: 1 } }))).toBe(
      'Delete 1 sensor',
    );
    expect(
      operationTitle(t, op(1, 'event_rules.enable_many', { params: { rules: 3, enabled: false } })),
    ).toBe('Disable 3 event rules');
    expect(
      operationTitle(
        t,
        op(1, 'config_backup.run', { target: { type: 'device', id: 4, name: 'core-sw' } }),
      ),
    ).toBe('Configuration backup: core-sw');
    expect(operationTitle(t, op(1, 'tree.move', { params: { devices: 3, groups: 2 } }))).toBe(
      'Move 5 items',
    );
  });

  it('Hebrew titles use the two-form plural', async () => {
    await i18n.changeLanguage('he');
    expect(operationTitle(t, op(1, 'sensors.bulk_delete', { params: { sensors: 2 } }))).toBe(
      'מחיקת 2 חיישנים',
    );
    expect(operationTitle(t, op(1, 'sensors.bulk_delete', { params: { sensors: 1 } }))).toBe(
      'מחיקת חיישן אחד',
    );
    await i18n.changeLanguage('en');
  });

  it('the counters line leaves zero counters out and marks capped', () => {
    expect(countersLine(t, op(1, 'discovery.scan', { counters: { found: 12, new: 4 } }))).toBe(
      '12 found · 4 new',
    );
    expect(countersLine(t, op(1, 'discovery.scan', { counters: { found: 0 } }))).toBe('');
    expect(
      countersLine(t, op(1, 'export.assistant_table', { counters: { rows: 5000, capped: 1 } })),
    ).toBe('5,000 rows · cut at the row limit');
  });

  it('progress text, percentage (clamped) and indeterminate', () => {
    const running = op(1, 'discovery.scan', {
      state: 'running',
      finished_at: null,
      progress: { done: 120, total: 254, unit: 'hosts' },
    });
    expect(progressText(t, running)).toBe('120 of 254 hosts');
    expect(progressPct(running)).toBeCloseTo(47.24, 1);
    const over = { ...running, progress: { done: 300, total: 254, unit: 'rows' as const } };
    expect(progressPct(over)).toBe(100);
    expect(progressText(t, over)).toBe('300 of 254 rows'); // the number stays exact
    const ind = { ...running, progress: { done: 7, total: null, unit: 'rows' as const } };
    expect(progressPct(ind)).toBeNull();
    expect(progressText(t, ind)).toBe('7 rows');
    expect(progressText(t, op(1, 'ports.refresh'))).toBe('');
  });

  it('interrupted says what was done', () => {
    const o = op(1, 'sensors.bulk_impact', {
      state: 'interrupted',
      error_code: 'restart',
      progress: { done: 3000, total: 10000, unit: 'sensors' },
    });
    expect(stoppedText(t, o)).toBe(
      'Done before it stopped: 3,000 of 10,000 sensors; those stay done.',
    );
    expect(stoppedText(t, { ...o, error_code: 'shutdown' })).toMatch(
      /shut down while it ran. Done before it stopped: 3,000/,
    );
    expect(stoppedText(t, op(1, 'sensors.bulk_impact'))).toBeNull();
  });

  it('result routes per result type; unavailable → null', () => {
    const r = (
      type: NonNullable<Operation['result']>['type'],
      id: number | null,
      key: string | null = null,
    ) =>
      resultRoute(
        op(1, 'discovery.scan', { result: { type, id, key, available: true, reason: null } }),
      );
    expect(r('discovery_scan', 57)).toBe('/discovery/scans/57');
    expect(r('device', 4, 'ports')).toBe('/devices/4?tab=ports');
    expect(r('digest', null, '2026-12-01')).toBe('/assistant/digests/2026-12-01');
    expect(r('template_walk', 9)).toBe('/templates?walk=9');
    expect(r('alert_rule', 3)).toBe('/notifications?tab=rules&rule=3');
    expect(r('syslog_filter', 2)).toBe('/logs?tab=protection');
    expect(
      resultRoute(
        op(1, 'discovery.scan', {
          result: { type: 'discovery_scan', id: 5, key: null, available: false, reason: 'gone' },
        }),
      ),
    ).toBeNull();
  });

  it('own screens: result routes, fixed routes, query params; dialog kinds have none', () => {
    const scan = op(1, 'discovery.scan', {
      result: { type: 'discovery_scan', id: 57, key: null, available: true, reason: null },
    });
    expect(isOnOwnScreen(scan, '/discovery/scans/57', '')).toBe(true);
    expect(isOnOwnScreen(scan, '/discovery/scans/58', '')).toBe(false);
    const ports = op(1, 'ports.refresh', {
      result: { type: 'device', id: 4, key: 'ports', available: true, reason: null },
    });
    expect(isOnOwnScreen(ports, '/devices/4', '?tab=ports')).toBe(true);
    expect(isOnOwnScreen(ports, '/devices/4', '?tab=sensors')).toBe(false);
    expect(isOnOwnScreen(op(1, 'topology.refresh'), '/topology', '')).toBe(true);
    expect(isOnOwnScreen(op(1, 'syslog.cleanup'), '/logs', '?tab=protection&x=1')).toBe(true);
    expect(
      isOnOwnScreen(
        op(1, 'discovery.import', { params: { scan_id: 9 } }),
        '/discovery/scans/9',
        '',
      ),
    ).toBe(true);
    expect(isOnOwnScreen(op(1, 'sensors.bulk_delete'), '/', '')).toBe(false);
    expect(isOnOwnScreen(op(1, 'export.audit_csv'), '/audit', '')).toBe(false);
    // [1.10.0 search] QA: the Flows page is not the flow-records export's own screen
    expect(isOnOwnScreen(op(1, 'export.flow_records_csv'), '/flows', '')).toBe(false);
    expect(isOnOwnScreen(op(1, 'export.flow_records_csv'), '/flows', '?scope=cloud&q=x')).toBe(
      false,
    );
  });

  it('toast preference and tone', () => {
    expect(toastAllowed('all', 'succeeded')).toBe(true);
    expect(toastAllowed('all', 'running')).toBe(false);
    expect(toastAllowed('failures', 'succeeded')).toBe(false);
    expect(toastAllowed('failures', 'cancelled')).toBe(false);
    for (const s of ['failed', 'partial', 'interrupted'] as const)
      expect(toastAllowed('failures', s)).toBe(true);
    expect(toastAllowed('off', 'failed')).toBe(false);
    expect(toastTone('succeeded')).toBe('success');
    expect(toastTone('interrupted')).toBe('error');
    expect(toastTone('partial')).toBe('info');
    expect(toastTone('cancelled')).toBe('info');
  });

  it('finish text', () => {
    expect(
      finishText(
        t,
        op(1, 'discovery.scan', { params: { profile_name: 'HQ' }, counters: { new: 4 } }),
      ),
    ).toBe('Discovery scan: HQ finished: 4 new');
    expect(finishText(t, op(1, 'topology.refresh', { state: 'failed' }))).toBe(
      'Network map refresh failed',
    );
  });

  it('the button: badge, 99+, dot priority, exact accessible name', () => {
    const s = { running: 2, queued: 0, unseen: 1, unseen_failed: 0, unseen_partial: 0 };
    expect(summaryBadge(s)).toEqual({ count: 2, dot: null });
    expect(summaryBadge({ ...s, running: 0 })).toEqual({ count: 0, dot: 'muted' });
    expect(summaryBadge({ ...s, running: 0, unseen_partial: 1 }).dot).toBe('warning');
    expect(summaryBadge({ ...s, running: 0, unseen_failed: 1, unseen_partial: 1 }).dot).toBe(
      'down',
    );
    expect(summaryBadge(undefined)).toEqual({ count: 0, dot: null });
    expect(badgeText(99)).toBe('99');
    expect(badgeText(150)).toBe('99+');
    expect(buttonLabel(t, s)).toBe('My operations, 2 running, 1 finished not seen');
    expect(buttonLabel(t, { ...s, running: 150 })).toBe(
      'My operations, 150 running, 1 finished not seen',
    );
  });

  it('too_many_operations in Hebrew keeps the numbers LTR', async () => {
    await i18n.changeLanguage('he');
    const m = operationErrorMessage(
      t,
      new ApiError(409, 'too_many_operations', 'x', [{ max: 1000, active: 1000 } as never]),
    );
    expect(m).toContain('\u20661,000\u2069');
    expect(m).toMatch(/^כבר יש לך/);
    await i18n.changeLanguage('en');
  });

  it('the Hebrew accessible name of the contract', async () => {
    await i18n.changeLanguage('he');
    expect(
      buttonLabel(t, { running: 2, queued: 0, unseen: 1, unseen_failed: 0, unseen_partial: 0 }),
    ).toBe('הפעולות שלי, 2 פועלות, 1 הסתיימה ולא נראתה');
    await i18n.changeLanguage('en');
  });

  it('[ops] error codes are translated; others fall back', () => {
    expect(operationErrorMessage(t, new ApiError(409, 'not_cancellable', 'x'))).toBe(
      'This operation cannot be cancelled now.',
    );
    expect(
      operationErrorMessage(
        t,
        new ApiError(409, 'export_space', 'x', [
          { limit: 'max_total_mb', used_mb: 5100, free_mb: 900, limit_mb: 5120 } as never,
        ]),
      ),
    ).toMatch(/5100 MB used, 900 MB free, limit 5120 MB/);
    expect(
      operationErrorMessage(
        t,
        new ApiError(409, 'too_many_operations', 'x', [{ max: 20, active: 20 } as never]),
      ),
    ).toBe(
      'You already have \u206620\u2069 active operations (the limit is \u206620\u2069). Wait for one to finish or ask an administrator to raise the limit.',
    );
    expect(operationErrorMessage(t, new ApiError(409, 'too_many_operations', 'x'))).toMatch(
      /maximum number of active operations/,
    );
    expect(operationErrorMessage(t, new ApiError(404, 'not_found', 'x'))).toBe(
      t('errors.not_found'),
    );
  });
});
