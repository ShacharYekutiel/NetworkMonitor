// [ops] Item results of template.apply / discovery.import: the old responses are rebuilt exactly and
// shown with the old components (every old field), "showing N of M" when capped; the existing
// problems result names the channels as the old toast did.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { DeviceTemplate, ExistingProblemsPreview } from '../../api/types';
import { mockFetch, Wrap } from '../../test/v13';
import { mkItem, mkOp, opsRoutes } from '../../test/opsFixtures';
import { ApplyOperationResult } from '../Templates';
import { ExistingResult } from '../alerts/ExistingProblems';
import {
  applyResultFromItems,
  ImportOperationResult,
  importRowsFromItems,
} from './OperationResults';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const applyItems = [
  mkItem(
    1,
    'created',
    { type: 'sensor', id: 20, name: 'CPU' },
    { detail: { type: 'snmp_custom' } },
  ),
  mkItem(
    2,
    'replaced',
    { type: 'sensor', id: 3, name: 'Old CPU' },
    { detail: { type: 'snmp_custom' } },
  ),
  mkItem(3, 'removed', { type: 'sensor', id: 12, name: 'GE1/0/2 traffic' }),
  mkItem(4, 'kept_important', { type: 'sensor', id: 13, name: 'GE1/0/1 traffic' }),
  mkItem(
    5,
    'skipped',
    { type: 'sensor', id: null, name: 'Ping' },
    {
      code: 'exists',
      message: null,
      detail: { type: 'ping' },
    },
  ),
];
const applyOp = mkOp(7, 'template.apply', {
  target: { type: 'device', id: 9, name: 'sw' },
  params: { template_id: 'comware' },
  counters: { created: 1, removed: 1, exists: 1 },
  results_total: 5,
  results_stored: 5,
});

const importItems = [
  mkItem(
    1,
    'created',
    { type: 'device', id: 41, name: 'core-sw' },
    {
      detail: {
        result_id: 501,
        ip: '10.0.0.1',
        template_id: 'comware',
        sensors_created: 4,
        sensors_skipped: [
          { name: 'Fan', type: 'snmp_custom', reason: 'not_applicable', message: null },
        ],
        sensors_skipped_total: 1,
        snmp_mode: 'profile',
        snmp_profile_id: 2,
        snmp_profile_name: 'Lab v3',
        ssh_mode: null,
        ssh_profile_id: null,
        ssh_profile_name: null,
      },
    },
  ),
  mkItem(
    2,
    'failed',
    { type: 'discovery_result', id: 502, name: '10.0.0.2' },
    {
      code: 'device_exists',
      message: 'exists',
      detail: { result_id: 502, ip: '10.0.0.2', device_id: 8 },
    },
  ),
  mkItem(
    3,
    'failed',
    { type: 'discovery_result', id: 503, name: '10.0.0.3' },
    {
      code: 'internal_error',
      message: 'boom',
      detail: { result_id: 503, ip: '10.0.0.3', device_id: null },
    },
  ),
  mkItem(
    4,
    'not_started',
    { type: 'discovery_result', id: 504, name: '10.0.0.4' },
    {
      code: 'cancelled',
      detail: { result_id: 504, ip: '10.0.0.4' },
    },
  ),
];

describe('[ops] template.apply results', () => {
  it('rebuilds every field of the old ApplyTemplateResult', () => {
    expect(applyResultFromItems(applyOp, applyItems)).toEqual({
      device_id: 9,
      template_id: 'comware',
      created: [{ sensor_id: 20, name: 'CPU', type: 'snmp_custom' }],
      replaced: [{ sensor_id: 3, name: 'Old CPU', type: 'snmp_custom' }],
      removed: [{ sensor_id: 12, name: 'GE1/0/2 traffic' }],
      kept_important: [{ sensor_id: 13, name: 'GE1/0/1 traffic' }],
      skipped: [{ name: 'Ping', type: 'ping', reason: 'exists', message: '' }],
    });
  });

  it('shows the old lists (sensor links, replaced, removed, skipped) and "showing N of M"', async () => {
    mockFetch(opsRoutes({ ...applyOp, results_total: 9 }, applyItems));
    render(
      <Wrap>
        <ApplyOperationResult op={{ ...applyOp, results_total: 9 }} />
      </Wrap>,
    );
    const r = await screen.findByTestId('apply-result');
    expect(within(r).getByRole('link', { name: 'CPU' }).getAttribute('href')).toBe('/sensors/20');
    expect(within(r).getByTestId('apply-replaced').textContent).toContain('Old CPU');
    expect(within(r).getByTestId('apply-removed').textContent).toContain('GE1/0/2 traffic');
    expect(r.textContent).toContain('Ping');
    expect(screen.getByTestId('ops-results-capped').textContent).toBe(
      'Showing 5 of 9 items (the rest were counted, not kept).',
    );
  });
});

describe('[ops] discovery.import results', () => {
  it('rebuilds the old import rows', () => {
    const { rows, names } = importRowsFromItems(importItems);
    expect(rows).toEqual([
      {
        kind: 'created',
        result_id: 501,
        ip: '10.0.0.1',
        device_id: 41,
        device_name: 'core-sw',
        template_id: 'comware',
        sensors_created: 4,
        sensors_skipped: [
          { name: 'Fan', type: 'snmp_custom', reason: 'not_applicable', message: '' },
        ],
        snmp_mode: 'profile',
        snmp_profile_id: 2,
        ssh_mode: null,
        ssh_profile_id: null,
      },
      {
        kind: 'error',
        result_id: 502,
        ip: '10.0.0.2',
        code: 'device_exists',
        message: 'exists',
        device_id: 8,
        retry: false,
        timedOut: false,
      },
      {
        kind: 'error',
        result_id: 503,
        ip: '10.0.0.3',
        code: 'internal_error',
        message: 'boom',
        device_id: null,
        retry: true,
        timedOut: false,
      },
      { kind: 'missing', result_id: 504, ip: '10.0.0.4' },
    ]);
    expect(names).toEqual([{ id: 501, snmp_profile_name: 'Lab v3', ssh_profile_name: null }]);
  });

  it('shows the old summary: device link, template, sensors, credentials, skipped, errors', async () => {
    const op = mkOp(8, 'discovery.import', {
      state: 'partial',
      results_total: 4,
      results_stored: 4,
      counters: { created: 1, failed: 2, not_started: 1 },
    });
    mockFetch(opsRoutes(op, importItems));
    const templates = [
      { id: 'comware', name: { en: 'HPE Comware' } },
    ] as unknown as DeviceTemplate[];
    render(
      <Wrap>
        <ImportOperationResult op={op} templates={templates} />
      </Wrap>,
    );
    const s = await screen.findByTestId('import-summary');
    expect(within(s).getByRole('link', { name: 'core-sw' }).getAttribute('href')).toBe(
      '/devices/41',
    );
    expect(s.textContent).toContain('10.0.0.1');
    expect(s.textContent).toContain('4 sensors created');
    expect(within(s).getByTestId('import-cred-saved').textContent).toBe(
      'SNMP: linked to profile Lab v3',
    );
    expect(s.textContent).toContain('Fan');
    expect(within(s).getByRole('link', { name: 'Open device' }).getAttribute('href')).toBe(
      '/devices/8',
    );
    expect(s.textContent).toContain('Not imported — retry');
    expect(s.textContent).toContain('Hosts to retry are still selected.');
    expect(screen.queryByTestId('ops-results-capped')).toBeNull();
  });
});

describe('[ops] existing problems result', () => {
  const preview = {
    sensor_count: 5,
    summary: { channels: [{ name: 'mail' }, { name: 'tg' }], messages: 2 },
    notify: { messages: 50 },
  } as unknown as ExistingProblemsPreview;

  it('names the channels that got the summary and the ones that did not', async () => {
    const op = mkOp(9, 'alert_rule.existing_problems', {
      state: 'partial',
      counters: { messages_sent: 1, messages_failed: 1 },
      failures_total: 1,
      failures_stored: 1,
    });
    mockFetch((_m, url) =>
      url.startsWith('/api/operations/9/failures')
        ? {
            status: 200,
            body: {
              items: [
                { seq: 1, item: { type: 'channel', id: 2, name: 'tg' }, code: 'x', message: null },
              ],
              total: 1,
              page: 1,
              page_size: 1000,
            },
          }
        : undefined,
    );
    render(
      <Wrap>
        <ExistingResult op={op} action="summary" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(await screen.findByText('Summary sent to mail')).toBeTruthy();
    expect(screen.getByText('Summary could not be sent to tg (see the event log)')).toBeTruthy();
  });

  it('a replayed request says nothing was sent again', () => {
    mockFetch(() => undefined);
    render(
      <Wrap>
        <ExistingResult
          op={mkOp(10, 'alert_rule.existing_problems')}
          action="summary"
          preview={preview}
          replayed
        />
      </Wrap>,
    );
    expect(screen.getByText('Already done earlier — nothing sent again.')).toBeTruthy();
  });

  it("notify: the result is the operation's counter, not the pre-run estimate (en + he)", async () => {
    mockFetch(() => undefined);
    const op = mkOp(11, 'alert_rule.existing_problems', { counters: { notifications: 6 } });
    const view = render(
      <Wrap>
        <ExistingResult op={op} action="notify" preview={preview} replayed={false} />
      </Wrap>,
    );
    const line = () => within(screen.getByTestId('existing-result')).getAllByRole('paragraph')[0];
    expect(screen.getByText('6 notifications queued for sending')).toBeTruthy();
    expect(screen.queryByText(/queued: 50 messages/)).toBeNull();
    expect(line().className).toContain('text-status-up');
    await i18n.changeLanguage('he');
    view.rerender(
      <Wrap>
        <ExistingResult op={op} action="notify" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(await screen.findByText('6 התראות נכנסו לתור השליחה')).toBeTruthy();
    expect(screen.queryByText(/50/)).toBeNull();
  });

  it('notify: nothing queued says so', () => {
    mockFetch(() => undefined);
    render(
      <Wrap>
        <ExistingResult
          op={mkOp(12, 'alert_rule.existing_problems', { counters: {} })}
          action="notify"
          preview={preview}
          replayed={false}
        />
      </Wrap>,
    );
    expect(screen.getByText('No notification was queued.')).toBeTruthy();
  });

  it('summary: counts from the counters when the channel names do not match them', async () => {
    mockFetch(() => undefined);
    // 3 messages sent although the confirmed preview listed 2 channels: no names, the real count
    const op = mkOp(13, 'alert_rule.existing_problems', {
      counters: { messages_sent: 3, messages_failed: 0 },
    });
    const view = render(
      <Wrap>
        <ExistingResult op={op} action="summary" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(screen.getByText('Summary sent: 3 messages')).toBeTruthy();
    expect(screen.queryByText('Summary sent to mail, tg')).toBeNull();
    await i18n.changeLanguage('he');
    view.rerender(
      <Wrap>
        <ExistingResult op={op} action="summary" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(await screen.findByText('הסיכום נשלח: 3 הודעות')).toBeTruthy();
  });

  it('summary: the channel names when the counters agree (en + he)', async () => {
    mockFetch(() => undefined);
    const op = mkOp(14, 'alert_rule.existing_problems', {
      counters: { messages_sent: 2, messages_failed: 0 },
    });
    const view = render(
      <Wrap>
        <ExistingResult op={op} action="summary" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(screen.getByText('Summary sent to mail, tg')).toBeTruthy();
    await i18n.changeLanguage('he');
    view.rerender(
      <Wrap>
        <ExistingResult op={op} action="summary" preview={preview} replayed={false} />
      </Wrap>,
    );
    expect(await screen.findByText('הסיכום נשלח אל mail, tg')).toBeTruthy();
  });
});
