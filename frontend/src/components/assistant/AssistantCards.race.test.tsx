// Stale-closure races of the assistant settings cards: Save right after the stored values were
// filled in (load, a refetch, another card's save) must send what the card shows.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import i18n from '../../i18n';
import type { AssistantSettings, Settings } from '../../api/types';
import type { KnowledgeSettings } from '../../api/types3b';
import { clickWhenReady, RaceProbe, stubFetch, swappable } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { DataSharingCard, KnowledgeCard, PricesForm } from './AssistantSettingsTab';
import { ChatModelsCard } from './ChatModelsCard';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const base: AssistantSettings = {
  enabled: false,
  state: 'disabled',
  state_error: null,
  auth_mode: 'access_key',
  region: 'us-east-1',
  model_id: 'us.anthropic.claude-x-v1:0',
  model_id_light: null,
  endpoint_url: null,
  control_endpoint_url: null,
  proxy_mode: 'env',
  proxy_url: null,
  prompt_caching: true,
  access_key_id: 'AKIAABCDEFGHIJKLMNOP',
  secret_access_key: null,
  secret_access_key_set: true,
  secret_access_key_unreadable: false,
  access_key_created_at: null,
  ra_region: null,
  ra_endpoint_url: null,
  ra_trust_anchor_arn: null,
  ra_profile_arn: null,
  ra_role_arn: null,
  ra_session_seconds: 3600,
  certificate: null,
  send_config_excerpts: false,
  redact_internal_ips: false,
  internal_cidrs: [],
  chat_redact_ips: true,
  prices: {
    currency: 'USD',
    input_per_mtok: null,
    output_per_mtok: null,
    cache_read_per_mtok: null,
    cache_write_per_mtok: null,
  },
  last_test: null,
  warnings: [],
};

const settings = {} as Settings;

function routes(method: string, url: string, body: unknown) {
  if (method === 'PUT' && url === '/api/assistant/settings')
    return { status: 200, body: { ...base, ...(body as object) } };
  return undefined;
}

const putBody = async (calls: { method: string; url: string; body: unknown }[], url: string) => {
  await waitFor(() => expect(calls.some((c) => c.method === 'PUT' && c.url === url)).toBe(true));
  return calls.find((c) => c.method === 'PUT' && c.url === url)!.body as Record<string, unknown>;
};

/** Renders `card(s)` with the stored settings `base`, then changes them to `next` from outside. */
async function afterStoredChange(
  card: (s: AssistantSettings) => ReactNode,
  next: AssistantSettings,
  ready: () => boolean,
  target: () => HTMLElement | null,
) {
  const calls = stubFetch(routes);
  const { Host, swap } = swappable(base);
  render(
    <Wrap>
      <RaceProbe>
        <Host render={card} />
      </RaceProbe>
    </Wrap>,
  );
  const clicked = clickWhenReady(ready, target);
  swap(next);
  await clicked;
  return calls;
}

describe('assistant settings cards: Save right after the stored values changed', () => {
  it('data sharing sends the shown privacy choices', async () => {
    const next: AssistantSettings = {
      ...base,
      send_config_excerpts: true,
      redact_internal_ips: true,
      internal_cidrs: ['10.0.0.0/8'],
      chat_redact_ips: false,
    };
    const box = () => screen.getByTestId('assistant-privacy');
    const calls = await afterStoredChange(
      (s) => <DataSharingCard s={s} settings={settings} />,
      next,
      () =>
        (within(box()).getByLabelText('Send configuration excerpts') as HTMLInputElement).checked,
      () => box().querySelector('button[type="submit"]'),
    );
    expect(await putBody(calls, '/api/assistant/settings')).toEqual({
      send_config_excerpts: true,
      redact_internal_ips: true,
      internal_cidrs: ['10.0.0.0/8'],
      chat_redact_ips: false,
    });
  });

  it('prices sends the shown prices', async () => {
    const next: AssistantSettings = {
      ...base,
      prices: { ...base.prices, input_per_mtok: 3, output_per_mtok: 15 },
    };
    const box = () => screen.getByTestId('assistant-prices');
    const calls = await afterStoredChange(
      (s) => <PricesForm s={s} />,
      next,
      () => !!within(box()).queryByDisplayValue('15'),
      () => box().querySelector('button[type="submit"]'),
    );
    expect((await putBody(calls, '/api/assistant/settings')).prices).toEqual({
      currency: 'USD',
      input_per_mtok: 3,
      output_per_mtok: 15,
      cache_read_per_mtok: null,
      cache_write_per_mtok: null,
    });
  });

  it('chat models sends the shown list (never an empty one)', async () => {
    const next: AssistantSettings = {
      ...base,
      chat_models: [{ id: 'us.anthropic.claude-y-v1:0', label: 'Model Y' }],
    };
    const box = () => screen.getByTestId('assistant-chat-models');
    const calls = await afterStoredChange(
      (s) => <ChatModelsCard s={s} />,
      next,
      () => !!within(box()).queryByDisplayValue('us.anthropic.claude-y-v1:0'),
      () => box().querySelector('button[type="submit"]'),
    );
    expect((await putBody(calls, '/api/assistant/settings')).chat_models).toEqual([
      { id: 'us.anthropic.claude-y-v1:0', label: 'Model Y' },
    ]);
  });
});

const kb: KnowledgeSettings = {
  enabled: false,
  knowledge_base_id: 'ABCDEFGHIJ',
  region: 'eu-central-1',
  endpoint_url: null,
  results: 7,
  min_score: 0.4,
  description: 'Runbooks',
  last_test: null,
};

function renderKb() {
  const calls = stubFetch((method, url, body) => {
    if (url === '/api/assistant/knowledge')
      return { status: 200, body: method === 'PUT' ? { ...kb, ...(body as object) } : kb };
    if (method === 'POST' && url === '/api/assistant/knowledge/test')
      return {
        status: 200,
        body: {
          ok: true,
          test_id: 'kb-1',
          expires_at: new Date(Date.now() + 600_000).toISOString(),
          results: 3,
          first_source: null,
          ms: 40,
          error: null,
        },
      };
    return undefined;
  });
  render(
    <Wrap>
      <RaceProbe>
        <KnowledgeCard assistantKey="access_key|us-east-1|m|" />
      </RaceProbe>
    </Wrap>,
  );
  return calls;
}

describe('assistant knowledge base', () => {
  it('Save straight after load sends the loaded settings', async () => {
    const calls = renderKb();
    const box = () => screen.getByTestId('assistant-kb');
    await clickWhenReady(
      () => !!within(box()).queryByDisplayValue('ABCDEFGHIJ'),
      () => within(box()).getByRole('button', { name: 'Save' }),
    );
    expect(await putBody(calls, '/api/assistant/knowledge')).toEqual({
      knowledge_base_id: 'ABCDEFGHIJ',
      region: 'eu-central-1',
      endpoint_url: null,
      results: 7,
      min_score: 0.4,
      description: 'Runbooks',
    });
  });

  it('the switch right after a successful test sends that test id', async () => {
    const calls = renderKb();
    await screen.findByDisplayValue('ABCDEFGHIJ');
    const sw = () => screen.getByRole('switch') as HTMLButtonElement;
    expect(sw().disabled).toBe(true);
    const clicked = clickWhenReady(() => !sw().disabled, sw);
    fireEvent.click(screen.getByTestId('kb-test'));
    await clicked;
    const put = await putBody(calls, '/api/assistant/knowledge');
    expect(put.enabled).toBe(true);
    expect(put.test_id).toBe('kb-1');
    expect(put.knowledge_base_id).toBe('ABCDEFGHIJ');
  });
});
