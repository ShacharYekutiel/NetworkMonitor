// Stale-closure races of the assistant connection form: the switch right after a successful test,
// and List models right after the stored settings changed.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import type { AssistantSettings } from '../../api/types';
import { clickWhenReady, RaceProbe, stubFetch, swappable, valueOf } from '../../test/mutationRace';
import { authRoutes, Wrap } from '../../test/v13';
import { ConnectionSettings } from './ConnectionSettings';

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

const testOk = (testId: string) => ({
  ok: true,
  test_id: testId,
  expires_at: new Date(Date.now() + 600_000).toISOString(),
  steps: [{ step: 'converse', ok: true, detail: 'ok', ms: 120, error_code: null }],
  via: 'direct',
  endpoint_host: 'bedrock-runtime.us-east-1.amazonaws.com',
  address_class: 'public',
  model_id: 'us.anthropic.claude-x-v1:0',
  time_to_first_event_ms: 300,
  usage: { input_tokens: 10, output_tokens: 5 },
  warnings: [],
  error: null,
});

function routes(method: string, url: string, body: unknown) {
  if (method === 'POST' && url === '/api/assistant/test')
    return { status: 200, body: testOk('t-1') };
  if (method === 'POST' && url === '/api/assistant/models')
    return { status: 200, body: { items: [] } };
  if (method === 'PUT' && url === '/api/assistant/settings')
    return { status: 200, body: { ...base, ...(body as object), state: 'ready' } };
  if (url.startsWith('/api/settings/public'))
    return { status: 200, body: { default_language: 'en', features: { audit: true } } };
  return authRoutes(method, url);
}

/** Lets the provider requests (session, public settings) finish before the change under test. */
const settle = () => act(() => new Promise((r) => setTimeout(r, 50)));

describe('assistant connection: requests carry what the screen shows', () => {
  it('the switch right after a successful test sends that test id', async () => {
    const calls = stubFetch(routes);
    render(
      <Wrap auth>
        <RaceProbe>
          <ConnectionSettings s={base} auditOn />
        </RaceProbe>
      </Wrap>,
    );
    const sw = () => screen.getByRole('switch') as HTMLButtonElement;
    expect(sw().disabled).toBe(true);
    const clicked = clickWhenReady(() => !sw().disabled, sw);
    fireEvent.click(screen.getByTestId('test-connection'));
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!.body as Record<string, unknown>;
    expect(put.enabled).toBe(true);
    expect(put.test_id).toBe('t-1');
    expect(put.region).toBe('us-east-1');
  });

  it('List models right after the stored settings changed asks with the shown values', async () => {
    const calls = stubFetch(routes);
    const { Host, swap } = swappable(base);
    render(
      <Wrap auth>
        <RaceProbe>
          <Host render={(s) => <ConnectionSettings s={s} auditOn />} />
        </RaceProbe>
      </Wrap>,
    );
    await settle();
    const clicked = clickWhenReady(
      () => valueOf(screen.getByTestId('region')) === 'eu-west-1',
      () => screen.getByRole('button', { name: 'List models' }),
    );
    // another administrator changed the region; the settings were refetched
    swap({ ...base, region: 'eu-west-1' });
    await clicked;
    await waitFor(() => expect(calls.some((c) => c.url === '/api/assistant/models')).toBe(true));
    const sent = calls.find((c) => c.url === '/api/assistant/models')!.body as {
      settings: Record<string, unknown>;
    };
    expect(sent.settings.region).toBe('eu-west-1');
  });
});
