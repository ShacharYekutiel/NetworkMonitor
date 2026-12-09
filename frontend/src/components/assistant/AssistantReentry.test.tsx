// Owner decision (1.9; [1.10.0] on the shared AWS connections): stored credentials must be entered
// again when an endpoint URL they are used against changes (assistant connection form, Knowledge
// Base form, default switch; the server stays authoritative and its 422 is prompted as well).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router';
import i18n from '../../i18n';
import { ToastProvider } from '../toast';
import type { AssistantSettings, AwsConnection } from '../../api/types';
import { ApiError } from '../../api/client';
import {
  connFormFrom,
  connReentry,
  kbReentry,
  reentryFromError,
  resolveConnection,
} from '../../lib/assistant';
import { mkCert, mkConn } from '../../test/aws';
import { ConnectionSettings } from './ConnectionSettings';
import { KnowledgeCard } from './AssistantSettingsTab';
import { stubFetch } from '../../test/mutationRace';

type Call = ReturnType<typeof stubFetch>[number];

const keys: AwsConnection = mkConn(1, 'Keys', {
  is_default: true,
  auth_mode: 'access_key',
  access_key_id: 'AKIAABCDEFGHIJKLMNOP',
  secret_access_key_set: true,
  certificate: null,
});
const ra: AwsConnection = mkConn(2, 'PKI', { certificate: mkCert() });
const chain: AwsConnection = mkConn(3, 'Host', { auth_mode: 'default_chain', certificate: null });

const base: AssistantSettings = {
  enabled: false,
  state: 'disabled',
  state_error: null,
  region: 'us-east-1',
  model_id: 'us.anthropic.claude-x-v1:0',
  model_id_light: null,
  endpoint_url: 'https://vpce-1.bedrock-runtime.us-east-1.vpce.amazonaws.com',
  control_endpoint_url: null,
  prompt_caching: true,
  connection_id: null,
  access: { mode: 'direct', role_arn: null, external_id: null },
  connection: null,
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
const EVIL = 'https://attacker.example';

let calls: Call[] = [];
let connections: AwsConnection[] = [keys, ra, chain];
let putAnswer: () => { status: number; body: unknown } = () => ({ status: 200, body: base });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  connections = [keys, ra, chain];
  putAnswer = () => ({ status: 200, body: base });
  calls = stubFetch((method, url) => {
    if (method === 'GET' && url === '/api/aws/connections')
      return { status: 200, body: connections };
    if (method === 'PUT' && url === '/api/assistant/settings') return putAnswer();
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
      <MemoryRouter>
        <ToastProvider>{children}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('connReentry (mirror of the server consumer rule)', () => {
  const f = connFormFrom(base);
  it("a changed or added URL needs the connection's stored secret; same URL, removal, typed do not", () => {
    expect(connReentry(f, base, keys)).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: EVIL }, base, keys)).toEqual(['secret_access_key']);
    expect(connReentry({ ...f, control_endpoint_url: EVIL }, base, keys)).toEqual([
      'secret_access_key',
    ]);
    expect(
      connReentry({ ...f, endpoint_url: base.endpoint_url!.toUpperCase() + '/' }, base, keys),
    ).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: '' }, base, keys)).toEqual([]);
    expect(
      connReentry({ ...f, endpoint_url: EVIL }, base, keys, { secret_access_key: 's' }),
    ).toEqual([]);
    const tok = { ...keys, session_token_set: true };
    expect(
      connReentry({ ...f, endpoint_url: EVIL }, base, tok, { secret_access_key: 's' }),
    ).toEqual(['session_token']);
  });
  it('default_chain is free; roles anywhere: uploaded key and pending CSR, not host files', () => {
    expect(connReentry({ ...f, endpoint_url: EVIL }, base, chain)).toEqual([]);
    expect(connReentry({ ...f, endpoint_url: EVIL }, base, ra)).toEqual(['certificate']);
    expect(
      connReentry({ ...f, endpoint_url: EVIL }, base, { ...ra, certificate_host_files: true }),
    ).toEqual([]);
    expect(kbReentry(null, EVIL, ra)).toEqual(['certificate']);
  });
  it('kbReentry: only an added or changed KB endpoint', () => {
    expect(kbReentry(null, '', keys)).toEqual([]);
    expect(kbReentry(EVIL, EVIL + '/', keys)).toEqual([]);
    expect(kbReentry(null, EVIL, keys)).toEqual(['secret_access_key']);
    expect(kbReentry(null, EVIL, chain)).toEqual([]);
  });
  it('the server 422 lists the inputs (field names only); the default resolves', () => {
    const e = new ApiError(422, 'credentials_required_for_endpoint_change', 'x', [
      { loc: ['body', 'secret_access_key'], msg: 'm' },
      { loc: ['body', 'session_token'], msg: 'm' },
    ]);
    expect(reentryFromError(e)).toEqual(['secret_access_key', 'session_token']);
    expect(reentryFromError(new ApiError(422, 'validation_error', 'x'))).toBeNull();
    expect(resolveConnection(null, connections)?.name).toBe('Keys');
    expect(resolveConnection('2', connections)?.name).toBe('PKI');
  });
});

describe('assistant connection form', () => {
  it('an endpoint change asks for the default connection secret; Save and Test wait for it; the value is sent once', async () => {
    render(wrap(<ConnectionSettings s={base} auditOn />));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/aws/connections')).toBe(true));
    const save = screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    const test = screen.getByTestId('test-connection') as HTMLButtonElement;
    expect(screen.queryByTestId('reentry')).toBeNull();
    fireEvent.change(screen.getByDisplayValue(base.endpoint_url!), { target: { value: EVIL } });
    await screen.findByTestId('reentry');
    expect(screen.getByText(/Secret access key of “Keys”/)).toBeTruthy();
    expect(save.disabled).toBe(true);
    expect(test.disabled).toBe(true);
    const secret = screen.getByTestId('reentry-secret') as HTMLInputElement;
    expect(secret.type).toBe('password');
    fireEvent.change(secret, { target: { value: 'typed-secret' } });
    expect(save.disabled).toBe(false);
    fireEvent.click(save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.body).toMatchObject({ endpoint_url: EVIL, secret_access_key: 'typed-secret' });
    expect(put.url).not.toMatch(/secret/);
  });
  it('roles anywhere: explains delete on Settings → AWS, save, upload', async () => {
    render(wrap(<ConnectionSettings s={{ ...base, connection_id: 2 }} auditOn />));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/aws/connections')).toBe(true));
    fireEvent.change(screen.getByDisplayValue(base.endpoint_url!), { target: { value: EVIL } });
    expect((await screen.findByTestId('reentry-certificate')).textContent).toMatch(
      /delete it on Settings → AWS/,
    );
    expect((screen.getByTestId('test-connection') as HTMLButtonElement).disabled).toBe(true);
  });
  it("the server's 422 on a connection move is prompted, then sent with the confirmation", async () => {
    let n = 0;
    putAnswer = () =>
      n++ === 0
        ? {
            status: 422,
            body: {
              error: {
                code: 'credentials_required_for_endpoint_change',
                message: 'The endpoint URL changed: enter the stored credentials again',
                details: [{ loc: ['body', 'secret_access_key'], msg: 'enter it again' }],
              },
            },
          }
        : { status: 200, body: base };
    render(wrap(<ConnectionSettings s={base} auditOn />));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/aws/connections')).toBe(true));
    await screen.findByRole('option', { name: 'Keys (Default)' });
    // the client does not predict a move between connections: the server decides
    fireEvent.change(screen.getByTestId('access-connection'), { target: { value: '1' } });
    expect(screen.queryByTestId('reentry')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByTestId('reentry');
    expect(screen.queryByRole('alert')).toBeNull(); // the prompt explains it, no error box
    fireEvent.change(screen.getByTestId('reentry-secret'), { target: { value: 'same-secret' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2));
    const second = calls.filter((c) => c.method === 'PUT')[1];
    expect(second.body).toMatchObject({ connection_id: 1, secret_access_key: 'same-secret' });
  });
  it('he: the explanation is translated', async () => {
    await i18n.changeLanguage('he');
    render(wrap(<ConnectionSettings s={base} auditOn />));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/aws/connections')).toBe(true));
    fireEvent.change(screen.getByDisplayValue(base.endpoint_url!), { target: { value: EVIL } });
    expect(await screen.findByText(/מפתח הגישה הסודי של "Keys"/)).toBeTruthy();
  });
});

describe('Knowledge Base form', () => {
  it('a new KB endpoint asks for the connection secret and sends it with Test', async () => {
    render(wrap(<KnowledgeCard assistantKey="k" conn={keys} />));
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
