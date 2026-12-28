// The alert-rule dialog hands "what to do about sensors already failing" to the page after the
// save succeeds. It must hand over the choice that was submitted with Save, not a value the form
// holds by the time the answer arrives.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import type { ExistingProblemsPreview, NotificationChannel } from '../api/types';
import { settle, stubFetch } from '../test/mutationRace';
import { authRoutes, Wrap } from '../test/v13';
import { ChannelModal, RuleModal } from './NotificationsPage';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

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

const channels = [
  { id: 1, name: 'mail', type: 'webhook', enabled: true },
] as unknown as NotificationChannel[];

describe('alert rule dialog: existing problems choice', () => {
  it('a new rule hands over the choice submitted with Save', async () => {
    const calls = stubFetch((method, url, body) => {
      if (method === 'POST' && url.startsWith('/api/alert-rules/existing-problems/preview'))
        return { status: 200, body: preview({ rule_id: null }) };
      if (method === 'POST' && url === '/api/alert-rules')
        return { status: 201, body: { id: 4, ...(body as object) }, delayMs: 200 };
      return authRoutes(method, url);
    });
    const onCreated = vi.fn();
    render(
      <Wrap auth>
        <RuleModal open onClose={() => {}} channels={channels} onCreated={onCreated} />
      </Wrap>,
    );
    await settle();
    fireEvent.change(screen.getByRole('textbox', { name: /name/i }), {
      target: { value: 'Core down' },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /^mail/ }));
    fireEvent.click(await screen.findByTestId('existing-choice-summary', {}, { timeout: 3000 }));
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.save') }));
    // while the save is in flight the operator clicks another choice
    fireEvent.click(screen.getByTestId('existing-choice-notify'));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(calls.some((c) => c.method === 'POST' && c.url === '/api/alert-rules')).toBe(true);
    expect(onCreated.mock.calls[0][1]).toBe('summary');
  });
});

describe('[help] alert rule and channel dialogs: every field has its (i) help', () => {
  it('rule: selected scope, escalation and reminders, existing problems', async () => {
    stubFetch((method, url) => {
      if (method === 'POST' && url.startsWith('/api/alert-rules/existing-problems/preview'))
        return { status: 200, body: preview({ rule_id: null }) };
      return authRoutes(method, url);
    });
    render(
      <Wrap auth>
        <HelpOn>
          <RuleModal open onClose={() => {}} channels={channels} />
        </HelpOn>
      </Wrap>,
    );
    await settle();
    fireEvent.click(screen.getByRole('checkbox', { name: /^mail/ }));
    await screen.findByTestId('existing-choice-summary', {}, { timeout: 3000 });
    fireEvent.click(screen.getByRole('radio', { name: /Selected sensors/ }));
    fireEvent.click(screen.getByRole('button', { name: /Escalation and reminders/ }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Escalate if not acknowledged' }));
    fireEvent.click(
      screen.getByRole('checkbox', { name: 'Remind until acknowledged or recovered' }),
    );
    const r = expectEveryFieldHasHelp(screen.getByRole('dialog'));
    expect(r.covered).toBe(r.fields);
    expect(r.fields).toBeGreaterThan(15);
  });

  for (const type of ['email', 'webhook', 'telegram', 'teams'] as const) {
    it(`channel: ${type}`, async () => {
      stubFetch((method, url) => authRoutes(method, url));
      render(
        <Wrap auth>
          <HelpOn>
            <ChannelModal open onClose={() => {}} offerDefaultRule />
          </HelpOn>
        </Wrap>,
      );
      await settle();
      fireEvent.change(screen.getByRole('combobox', { name: /Type/ }), {
        target: { value: type },
      });
      const r = expectEveryFieldHasHelp(screen.getByRole('dialog'));
      expect(r.covered).toBe(r.fields);
    });
  }
});
