// Stale-closure race: the walk id and the drafted YAML are set in a mutation's onSuccess. A click
// right after they appear (Cancel walk, Save) must use them, not the previous (empty) values.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { SnmpWalk, TemplateDraft } from '../../api/types';
import { clickWhenReady, RaceProbe, stubFetch } from '../../test/mutationRace';
import { authRoutes, Wrap } from '../../test/v13';
import { TemplateDraftWizard } from './TemplateDraftWizard';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0 };
const TREE = {
  groups: [
    {
      id: 7,
      name: 'Site',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: [
        {
          id: 11,
          name: 'sw-a',
          host: '10.0.0.11',
          status: 'up',
          enabled: true,
          status_counts: counts,
          sensors: [],
        },
      ],
    },
  ],
};

const walk = (status: SnmpWalk['status']): SnmpWalk => ({
  id: 41,
  device_id: 11,
  status,
  subtrees: ['1.3.6.1.2.1.1'],
  counts: { '1.3.6.1.2.1.1': 5 },
  total: status === 'running' ? 0 : 5,
  outcomes: [],
  error_code: null,
  error: null,
  started_at: '2026-12-01T10:00:00Z',
  finished_at: status === 'running' ? null : '2026-12-01T10:00:02Z',
});

const DRAFT: TemplateDraft = {
  walk_id: 41,
  yaml: 'id: acme_x100\n',
  valid: true,
  errors: [],
  warnings: [],
  notes: '',
  repair_rounds: 0,
  conversation_id: 1,
  usage: { input_tokens: 1, output_tokens: 1 },
};

function setup(status: SnmpWalk['status']) {
  const calls = stubFetch((method, url) => {
    if (method === 'GET' && url.startsWith('/api/tree')) return { status: 200, body: TREE };
    if (method === 'POST' && url === '/api/assistant/template-drafts/walks')
      return { status: 201, body: walk(status), delayMs: 20 };
    if (url.startsWith('/api/assistant/template-drafts/walks/41'))
      return { status: 200, body: walk(method === 'POST' ? 'cancelled' : status), delayMs: 500 };
    if (method === 'POST' && url === '/api/assistant/template-drafts')
      return { status: 200, body: DRAFT, delayMs: 20 };
    if (method === 'POST' && url === '/api/device-templates/user')
      return { status: 201, body: { template: {}, file: 'acme_x100.yaml', library: {} } };
    return authRoutes(method, url);
  });
  render(
    <Wrap auth>
      <RaceProbe>
        <TemplateDraftWizard onClose={() => {}} />
      </RaceProbe>
    </Wrap>,
  );
  return calls;
}

async function startWalk() {
  const device = await screen.findByRole('combobox', { name: 'Device' });
  await waitFor(() => expect((device as HTMLSelectElement).options.length).toBeGreaterThan(1));
  fireEvent.change(device, { target: { value: '11' } });
  return screen.getByTestId('walk-start');
}

describe('template draft wizard: clicks right after a step completes', () => {
  it('Cancel walk right after the walk started cancels that walk', async () => {
    const calls = setup('running');
    const start = await startWalk();
    const cancel = () => screen.queryByRole('button', { name: i18n.t('tdraft.cancelWalk') });
    const clicked = clickWhenReady(() => cancel() !== null, cancel);
    start.click();
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.url.endsWith('/cancel'))).toBe(true));
    expect(calls.find((c) => c.url.endsWith('/cancel'))!.url).toBe(
      '/api/assistant/template-drafts/walks/41/cancel',
    );
  });

  it('Save right after the draft appeared saves the drafted YAML', async () => {
    const calls = setup('ok');
    const start = await startWalk();
    fireEvent.click(start);
    const draft = await screen.findByTestId('draft-template');
    await waitFor(() => expect((draft as HTMLButtonElement).disabled).toBe(false));
    const save = () => screen.queryByTestId('save-user-template') as HTMLButtonElement | null;
    const clicked = clickWhenReady(() => save()?.disabled === false, save);
    draft.click();
    await clicked;
    const isSave = (c: { url: string }) => c.url === '/api/device-templates/user';
    await waitFor(() => expect(calls.some(isSave)).toBe(true));
    expect(calls.find(isSave)!.body).toEqual({ yaml: 'id: acme_x100\n', overwrite: false });
  });
});
