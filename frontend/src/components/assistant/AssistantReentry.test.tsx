// Owner decision: stored credentials must be entered again when an endpoint URL they are used
// against changes (connection form and Knowledge Base form; the server stays authoritative).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import i18n from '../../i18n';
import { ToastProvider } from '../toast';
import type { AssistantSettings, CertInfo } from '../../api/types';
import { connFormFrom, connReentry, kbReentry } from '../../lib/assistant';
import { ConnectionSettings } from './ConnectionSettings';
import { KnowledgeCard } from './AssistantSettingsTab';
import { stubFetch } from '../../test/mutationRace';

type Call = ReturnType<typeof stubFetch>[number];

const base: AssistantSettings = {
  enabled: false,
  state: 'disabled',
  state_error: null,
  auth_mode: 'access_key',
  region: 'us-east-1',
  model_id: 'us.anthropic.claude-x-v1:0',
  model_id_light: null,
  endpoint_url: 'https://vpce-1.bedrock-runtime.us-east-1.vpce.amazonaws.com',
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
const cert: CertInfo = {
  source: 'uploaded',
  subject: 'CN=x',
  issuer: 'CN=ca',
  serial_hex: '1234',
  serial_decimal: '4660',
  not_before: '2026-01-01T00:00:00Z',
  not_after: '2030-01-01T00:00:00Z',
  key_type: 'rsa',
  key_bits: 2048,
  sha256: 'ab',
  chain: [],
  uploaded_at: null,
  key_unreadable: false,
};
const EVIL = 'https://attacker.example';

let calls: Call[] = [];

beforeEach(async () => {
  await i18n.changeLanguage('en');
  calls = stubFetch((method, url) => {
    if (method === 'GET' && url === '/api/assistant/knowledge')
      return {
        status: 200,
        body: {
          enabled: false,
          knowledge_base_id: 'QAKBTEST01',
          region: null,
          endpoint_url: null,
          results: 5,
          min_score: 0,
          description: '',
          last_test: null,
        },
      };
    return { status: 200, body: { ok: false, error: { code: 'x', message: 'x' } } };
  });
});
afterEach(() => vi.unstubAllGlobals());

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return (
    <QueryClientProvider client={qc}>
      <ToastProvider>{children}</ToastProvider>
    </QueryClientProvider>
  );
}

describe('connReentry (mirror of the server rule)', () => {
  const f = connFormFrom(base);
  it('a changed or added URL needs the stored secret; same URL, removal and typed secret do not', () => {
    expect(connReentry(f, base)).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: EVIL }, base)).toEqual(['secret_access_key']);
    expect(connReentry({ ...f, control_endpoint_url: EVIL }, base)).toEqual(['secret_access_key']);
    expect(
      connReentry({ ...f, endpoint_url: base.endpoint_url!.toUpperCase() + '/' }, base),
    ).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: '' }, base)).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: EVIL, secret_access_key: 's' }, base)).toEqual([]);
    const tok = { ...base, session_token_set: true };
    expect(connReentry({ ...f, endpoint_url: EVIL, secret_access_key: 's' }, tok)).toEqual([
      'session_token',
    ]);
    expect(
      connReentry(
        { ...f, endpoint_url: EVIL, secret_access_key: 's', clear_session_token: true },
        tok,
      ),
    ).toEqual([]);
  });
  it('switching back onto stored material while URLs are configured (the KB one included)', () => {
    const dc = { ...base, auth_mode: 'default_chain' as const, endpoint_url: null };
    const g = connFormFrom(dc);
    expect(connReentry({ ...g, auth_mode: 'access_key' }, dc)).toEqual([]);
    expect(connReentry({ ...g, auth_mode: 'access_key' }, dc, EVIL)).toEqual(['secret_access_key']);
    expect(connReentry({ ...g, endpoint_url: EVIL }, dc)).toEqual([]); // default_chain: free
  });
  it('roles anywhere: uploaded key and pending CSR; host files are not stored material', () => {
    const ra = { ...base, auth_mode: 'roles_anywhere' as const, certificate: cert };
    const g = connFormFrom(ra);
    expect(connReentry({ ...g, ra_endpoint_url: EVIL }, ra)).toEqual(['certificate']);
    expect(
      connReentry({ ...g, ra_endpoint_url: EVIL }, { ...ra, certificate_host_files: true }),
    ).toEqual([]);
    expect(kbReentry(null, EVIL, ra)).toEqual(['certificate']);
  });
  it('kbReentry: only an added or changed KB endpoint', () => {
    expect(kbReentry(null, '', base)).toEqual([]);
    expect(kbReentry(EVIL, EVIL + '/', base)).toEqual([]);
    expect(kbReentry(null, EVIL, base)).toEqual(['secret_access_key']);
    expect(kbReentry(null, EVIL, { ...base, auth_mode: 'default_chain' })).toEqual([]);
  });
});

describe('connection form', () => {
  it('the secret becomes required after an endpoint change; Save and Test wait for it', () => {
    render(wrap(<ConnectionSettings s={base} auditOn />));
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    const test = screen.getByTestId('test-connection') as HTMLButtonElement;
    const secret = screen.getByTestId('secret-access-key');
    expect(test.disabled).toBe(false);
    fireEvent.change(screen.getByDisplayValue(base.endpoint_url!), { target: { value: EVIL } });
    expect(secret.getAttribute('aria-invalid')).toBe('true');
    expect(screen.getByText(/enter the secret access key again/i)).toBeTruthy();
    expect(save.disabled).toBe(true);
    expect(test.disabled).toBe(true);
    fireEvent.change(secret, { target: { value: 'typed-secret' } });
    expect(save.disabled).toBe(false);
    expect(test.disabled).toBe(false);
  });
  it('roles anywhere: explains delete, save, upload', () => {
    const ra = { ...base, auth_mode: 'roles_anywhere' as const, certificate: cert };
    render(wrap(<ConnectionSettings s={ra} auditOn />));
    expect(screen.queryByTestId('reentry-certificate')).toBeNull();
    fireEvent.change(screen.getByPlaceholderText('https://rolesanywhere.us-east-1.amazonaws.com'), {
      target: { value: EVIL },
    });
    expect(screen.getByTestId('reentry-certificate').textContent).toMatch(/upload the certificate/);
    expect((screen.getByTestId('test-connection') as HTMLButtonElement).disabled).toBe(true);
  });
  it('he: the explanation is translated', async () => {
    await i18n.changeLanguage('he');
    render(wrap(<ConnectionSettings s={base} auditOn />));
    fireEvent.change(screen.getByDisplayValue(base.endpoint_url!), { target: { value: EVIL } });
    expect(screen.getByText(/הזן שוב את מפתח הגישה הסודי/)).toBeTruthy();
  });
});

describe('Knowledge Base form', () => {
  it('a new KB endpoint asks for the connection secret and sends it with Test', async () => {
    render(wrap(<KnowledgeCard assistantKey="k" conn={base} />));
    const ep = await screen.findByPlaceholderText(
      'https://bedrock-agent-runtime.us-east-1.amazonaws.com',
    );
    await waitFor(() => expect(screen.getByDisplayValue('QAKBTEST01')).toBeTruthy());
    expect(screen.queryByTestId('kb-secret-access-key')).toBeNull();
    fireEvent.change(ep, { target: { value: EVIL } });
    const test = screen.getByTestId('kb-test') as HTMLButtonElement;
    expect(test.disabled).toBe(true);
    fireEvent.change(screen.getByTestId('kb-secret-access-key'), { target: { value: 'typed' } });
    expect(test.disabled).toBe(false);
    fireEvent.click(test);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const post = calls.find((c) => c.method === 'POST')!;
    expect(post.url).toBe('/api/assistant/knowledge/test');
    expect((post.body as { settings: object }).settings).toMatchObject({
      endpoint_url: EVIL,
      secret_access_key: 'typed',
    });
  });
});
