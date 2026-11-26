// [existing] Existing problems on rule create / enable: the preview text and numbers, the default
// choice, the confirmation step, the flood tick, idempotent request ids, the result toast and a
// language switch (no server text).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { AlertRule, ExistingProblemsPreview, ExistingProblemsResult } from '../../api/types';
import type { AlertRuleInput } from '../../api/endpoints';
import { mockFetch, Wrap } from '../../test/v13';
import {
  ExistingProblemsDialog,
  ExistingProblemsField,
  newRequestId,
  type ExistingChoice,
} from './ExistingProblems';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const ch = (id: number, name: string, messages: number, extra = {}) => ({
  channel_id: id,
  name,
  type: 'webhook' as const,
  messages,
  incident_messages: 0,
  individual_messages: 0,
  silent_joins: 0,
  already_notified: 0,
  ...extra,
});

function preview(over: Partial<ExistingProblemsPreview> = {}): ExistingProblemsPreview {
  return {
    rule_id: 4,
    sensor_count: 5,
    device_count: 2,
    by_status: { down: 4, warning: 1 },
    acknowledged: 1,
    in_maintenance: 0,
    flapping: 0,
    already_handled: 0,
    devices: {
      items: [
        {
          device_id: 1,
          device_name: 'core-sw',
          host: '10.0.0.2',
          group_id: 1,
          group_name: 'Default',
          sensor_count: 3,
          down: 3,
          warning: 0,
          grouped: true,
        },
        {
          device_id: 2,
          device_name: 'edge',
          host: '10.0.0.3',
          group_id: 1,
          group_name: 'Default',
          sensor_count: 2,
          down: 1,
          warning: 1,
          grouped: false,
        },
      ],
      total: 2,
      page: 1,
      page_size: 20,
    },
    flood_threshold: 20,
    summary: { messages: 2, listed_devices: 2, channels: [ch(1, 'mail', 1), ch(2, 'tg', 1)] },
    notify: {
      messages: 6,
      max_per_channel: 3,
      needs_flood_confirmation: false,
      channels: [
        ch(1, 'mail', 3, { incident_messages: 1, individual_messages: 2 }),
        ch(2, 'tg', 3, { incident_messages: 1, individual_messages: 2 }),
      ],
      incidents: 1,
      individual_sensors: 2,
      escalation: null,
      repeat_every_s: null,
    },
    last_action: null,
    ...over,
  };
}

const RULE = { id: 4, name: 'All', enabled: false } as AlertRule;

function result(over: Partial<ExistingProblemsResult> = {}): ExistingProblemsResult {
  return {
    id: 9,
    request_id: 'x',
    rule_id: 4,
    rule_name: 'All',
    action: 'summary',
    state: 'done',
    replayed: false,
    created_at: null,
    finished_at: null,
    actor: 'admin',
    sensor_count: 5,
    device_count: 2,
    summary: {
      channels: [
        { channel_id: 1, name: 'mail', type: 'webhook', ok: true },
        { channel_id: 2, name: 'tg', type: 'webhook', ok: true },
      ],
    },
    notify: null,
    ...over,
  };
}

describe('[existing] dialog', () => {
  it('enable: shows the preview, "do nothing" is the default and only enables the rule', async () => {
    const calls = mockFetch((m, u) =>
      m === 'GET' && u.startsWith('/api/alert-rules/4/existing-problems')
        ? { status: 200, body: preview() }
        : m === 'PATCH'
          ? { status: 200, body: { ...RULE, enabled: true } }
          : undefined,
    );
    const onClose = vi.fn();
    const onEnable = vi.fn(async () => undefined);
    render(
      <Wrap>
        <ExistingProblemsDialog rule={RULE} mode="enable" onClose={onClose} onEnable={onEnable} />
      </Wrap>,
    );
    await waitFor(() =>
      expect(screen.getByTestId('existing-headline').textContent).toBe(
        '5 sensors on 2 devices are already in a problem state this rule covers',
      ),
    );
    expect(screen.getByTestId('existing-by-status').textContent).toBe(
      'By status: 4 Down, 1 Warning',
    );
    expect((screen.getByTestId('existing-choice-none') as HTMLInputElement).checked).toBe(true);
    const notify = screen.getAllByTestId('existing-notify-channel').map((x) => x.textContent);
    expect(notify).toEqual([
      'mail: 3 messages (1 device message, 2 individual)',
      'tg: 3 messages (1 device message, 2 individual)',
    ]);
    expect(screen.getByTestId('existing-choices').textContent).toContain(
      '2 messages: one to each of mail, tg',
    );
    expect(screen.getByTestId('existing-choices').textContent).toContain(
      '1 acknowledged: not sent',
    );
    fireEvent.click(screen.getByTestId('existing-done'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onEnable).toHaveBeenCalledTimes(1);
    expect(calls.filter((c) => c.method === 'POST')).toEqual([]);
  });

  it('summary: confirmation step, one request id, enable before the action, toast', async () => {
    let posts = 0;
    const calls = mockFetch((m, u) => {
      if (m === 'GET' && u.startsWith('/api/alert-rules/4/existing-problems'))
        return { status: 200, body: preview() };
      if (m === 'POST' && u.startsWith('/api/alert-rules/4/existing-problems')) {
        posts += 1;
        return posts === 1
          ? {
              status: 409,
              body: { error: { code: 'action_in_progress', message: 'x', details: null } },
            }
          : { status: 200, body: result() };
      }
      return undefined;
    });
    const onEnable = vi.fn(async () => undefined);
    const onClose = vi.fn();
    render(
      <Wrap>
        <ExistingProblemsDialog rule={RULE} mode="enable" onClose={onClose} onEnable={onEnable} />
      </Wrap>,
    );
    await screen.findByTestId('existing-headline');
    fireEvent.click(screen.getByTestId('existing-choice-summary'));
    fireEvent.click(screen.getByTestId('existing-continue'));
    expect(screen.getByTestId('existing-confirm-text').textContent).toBe(
      '2 messages will be sent: one summary to each of mail, tg.',
    );
    fireEvent.click(screen.getByTestId('existing-confirm'));
    await screen.findByText('This is already being sent.');
    fireEvent.click(screen.getByTestId('existing-confirm'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const posted = calls.filter((c) => c.method === 'POST').map((c) => c.body);
    expect(posted).toHaveLength(2);
    expect(posted[0]).toEqual(posted[1]); // the same request id: never sent twice
    expect(posted[0]).toEqual({ request_id: expect.any(String), action: 'summary' });
    expect(onEnable).toHaveBeenCalledTimes(1);
    await screen.findByText('Summary sent to mail, tg');
  });

  it('notify above the threshold needs the explicit tick; a changed preview is shown again', async () => {
    const big = preview({
      notify: {
        ...preview().notify,
        messages: 50,
        max_per_channel: 25,
        needs_flood_confirmation: true,
        channels: [
          ch(1, 'mail', 25, { individual_messages: 25 }),
          ch(2, 'tg', 25, { individual_messages: 25 }),
        ],
      },
    });
    let gets = 0;
    let posts = 0;
    const calls = mockFetch((m, u) => {
      if (m === 'GET' && u.startsWith('/api/alert-rules/4/existing-problems')) {
        gets += 1;
        return { status: 200, body: big };
      }
      if (m === 'POST') {
        posts += 1;
        return posts === 1
          ? {
              status: 409,
              body: { error: { code: 'preview_changed', message: 'x', details: null } },
            }
          : {
              status: 200,
              body: result({
                action: 'notify',
                summary: null,
                notify: {
                  rows_created: 5,
                  messages: 50,
                  channels: big.notify.channels,
                  acknowledged: 0,
                  in_maintenance: 0,
                  flapping: 0,
                },
              }),
            };
      }
      return undefined;
    });
    const onClose = vi.fn();
    render(
      <Wrap>
        <ExistingProblemsDialog
          rule={{ ...RULE, enabled: true }}
          mode="created"
          initialChoice="notify"
          onClose={onClose}
        />
      </Wrap>,
    );
    // straight to the confirmation (chosen in the form)
    await screen.findByTestId('existing-confirm-step');
    expect(screen.getByTestId('existing-confirm-text').textContent).toBe(
      '5 sensors will be notified as new problems: 50 messages now.',
    );
    expect(screen.getByTestId('existing-flood').textContent).toBe(
      'This sends 25 messages to mail (more than 20). Telegram allows about 20 messages a minute per chat.',
    );
    const confirm = screen.getByTestId('existing-confirm') as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('Yes, send 50 messages'));
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);
    await screen.findByTestId('existing-changed');
    expect(gets).toBe(2); // the preview was loaded again
    expect((screen.getByTestId('existing-confirm') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByLabelText('Yes, send 50 messages'));
    fireEvent.click(screen.getByTestId('existing-confirm'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const body = calls.filter((c) => c.method === 'POST').at(-1)?.body;
    expect(body).toMatchObject({ action: 'notify', confirm_flood: true, expected_messages: 50 });
    await screen.findByText('5 sensors queued: 50 messages');
  });

  it('re-renders every text after a language switch (Hebrew)', async () => {
    mockFetch((m, u) =>
      m === 'GET' && u.startsWith('/api/alert-rules/4/existing-problems')
        ? { status: 200, body: preview() }
        : undefined,
    );
    render(
      <Wrap>
        <ExistingProblemsDialog rule={RULE} mode="enable" onClose={() => undefined} />
      </Wrap>,
    );
    await screen.findByTestId('existing-headline');
    await act(async () => {
      await i18n.changeLanguage('he');
    });
    expect(screen.getByTestId('existing-headline').textContent).toBe(
      '5 חיישנים ב-2 התקנים כבר נמצאים בתקלה שהכלל הזה מכסה',
    );
    expect(screen.getAllByTestId('existing-notify-channel')[0].textContent).toBe(
      'mail: 3 הודעות (הודעת התקן אחת, 2 נפרדות)',
    );
  });
});

describe('[existing] create form field', () => {
  it('debounces the draft preview and offers the choices only when something fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let count = 5;
    const calls = mockFetch((m, u) =>
      m === 'POST' && u.startsWith('/api/alert-rules/existing-problems/preview')
        ? { status: 200, body: preview({ rule_id: null, sensor_count: count }) }
        : undefined,
    );
    const onChange = vi.fn();
    let setDraft: (d: AlertRuleInput) => void = () => undefined;
    function Harness() {
      const [d, sd] = useState<AlertRuleInput>({ on_statuses: ['down', 'up'], channel_ids: [] });
      const [v, sv] = useState<ExistingChoice>('none');
      setDraft = sd;
      return (
        <ExistingProblemsField
          draft={d}
          value={v}
          onChange={(x) => {
            onChange(x);
            sv(x);
          }}
        />
      );
    }
    render(
      <Wrap>
        <Harness />
      </Wrap>,
    );
    // several changes within 400 ms: one request, with the last draft
    for (const ids of [[1], [1, 2], [2]]) {
      act(() => setDraft({ on_statuses: ['down', 'up'], channel_ids: ids }));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100);
      });
    }
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(0);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    await screen.findByTestId('existing-problems');
    expect(calls.filter((c) => c.method === 'POST')).toHaveLength(1);
    expect(calls[0].body).toEqual({ on_statuses: ['down', 'up'], channel_ids: [2] });
    expect((screen.getByTestId('existing-choice-none') as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByTestId('existing-choice-notify'));
    expect(onChange).toHaveBeenCalledWith('notify');
    count = 0;
    act(() => setDraft({ on_statuses: ['down'], channel_ids: [2] }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(450);
    });
    await screen.findByTestId('existing-none');
    expect(onChange).toHaveBeenLastCalledWith('none'); // nothing to choose any more
  });

  it('no request without a problem status or a channel', () => {
    const calls = mockFetch(() => undefined);
    render(
      <Wrap>
        <ExistingProblemsField
          draft={{ on_statuses: ['up'], channel_ids: [1] }}
          value="none"
          onChange={() => undefined}
        />
      </Wrap>,
    );
    expect(calls).toEqual([]);
  });
});

describe('[existing] request id', () => {
  it('is a version-4 UUID without crypto.randomUUID (plain http)', () => {
    const ids = new Set(Array.from({ length: 20 }, newRequestId));
    expect(ids.size).toBe(20);
    for (const id of ids)
      expect(id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  });
});
