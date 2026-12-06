// [1.8.1] The stored-secret gate of a saved node-table profile's connection test, in the three
// infra dialogs (vsphere, storage_api, http_api): `422 secret_required` → the explanation and one
// write-only input per named field → the retry sends them as `credentials`. The typed secret is
// never kept: not after closing the dialog, not for another target. he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState, type ReactNode } from 'react';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import type { PrivilegeReport } from '../../../api/infraVsphere';
import { HttpApiTestDialog } from './HttpApiTestDialog';
import { StorageTestDialog } from './StorageTestDialog';
import { VsphereTestDialog } from './VsphereTestDialog';
import { secretRequiredFields } from './testSecrets';
import { ApiError } from '../../../api/client';

const SECRET = 'Typed-Secret#42';
const TOKEN = 'tok-Typed-99';
const priv: PrivilegeReport = {
  state: 'read_only',
  method: 'ontap_role',
  excess: [],
  digest: null,
  checked_at: null,
  blocking: false,
  message_l10n: { en: 'Read only.', he: 'קריאה בלבד.' },
  notes: [],
};
const steps = [{ step: 'connect', ok: true, detail: '', ms: 3 }];

type Kind = 'vsphere' | 'storage' | 'http';
const KINDS: {
  kind: Kind;
  prefix: string;
  fields: string[];
  /** the saved profile with a stored secret (the field the up-front path asks for) */
  stored: Record<string, unknown>;
  upfront: string[];
  ok: unknown;
  dialog: (open: boolean, onClose: () => void) => ReactNode;
}[] = [
  {
    kind: 'vsphere',
    prefix: 'vsphere-test',
    fields: ['password'],
    stored: {
      username: 'm',
      password: null,
      password_set: true,
      port: 443,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    },
    upfront: ['password'],
    ok: {
      ok: true,
      kind: 'vsphere',
      host: '10.0.0.20',
      port: 443,
      ms: 5,
      steps,
      about: null,
      privileges: priv,
      certificate_sha256: null,
    },
    dialog: (open, onClose) => (
      <VsphereTestDialog open={open} onClose={onClose} name="VC ro" profileId={9} deviceId={8} />
    ),
  },
  {
    kind: 'storage',
    prefix: 'storage-test',
    fields: ['password'],
    stored: {
      auth: 'basic',
      username: 'm',
      password: null,
      password_set: true,
      port: 443,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    },
    upfront: ['password'],
    ok: {
      ok: true,
      kind: 'storage_api',
      host: '10.0.0.30',
      port: 443,
      ms: 5,
      steps,
      about: null,
      account: { scope: null, svm: null },
      privileges: priv,
      certificate_sha256: null,
    },
    dialog: (open, onClose) => (
      <StorageTestDialog open={open} onClose={onClose} name="ONTAP ro" profileId={9} deviceId={8} />
    ),
  },
  {
    kind: 'http',
    prefix: 'http-test',
    fields: ['password', 'token'],
    // bearer: only the token is asked (the stored password does not apply to this sign-in)
    stored: {
      auth: 'bearer',
      username: null,
      password: null,
      password_set: true,
      token: null,
      token_set: true,
      verify_tls: true,
      ca_pem: null,
      pinned_sha256: null,
    },
    upfront: ['token'],
    ok: {
      ok: true,
      kind: 'http_api',
      host: '10.0.0.40',
      port: 443,
      ms: 5,
      steps,
      http_status: 200,
      certificate_sha256: null,
    },
    dialog: (open, onClose) => (
      <HttpApiTestDialog open={open} onClose={onClose} name="API ro" profileId={9} deviceId={8} />
    ),
  },
];

const gate = (fields: string[]) => ({
  status: 422,
  body: {
    error: {
      code: 'secret_required',
      message: 'secret required for this target',
      details: fields.map((f) => ({
        loc: ['body', 'credentials', f],
        msg: 'required for this target',
      })),
    },
  },
});

/** First test → 422 naming `fields`; a test carrying every field → 200 `ok`. `stored`: the saved
 * profile's credentials as `GET /api/connection-profiles/9` answers them (write-only `*_set`). */
function routes(
  fields: string[],
  ok: unknown,
  lang: 'en' | 'he',
  stored?: Record<string, unknown>,
) {
  return (m: string, url: string, body: unknown) => {
    if (stored && m === 'GET' && url === '/api/connection-profiles/9')
      return {
        status: 200,
        body: { id: 9, kind: 'x', name: 'p', description: '', credentials: stored },
      };
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: lang,
          features: { infra_storage: true, infra_virtualization: true, infra_servers: true },
        },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: {
          groups: [
            {
              id: 1,
              name: 'Lab',
              children: [],
              devices: [
                { id: 8, name: 'dev8', host: '10.0.0.8', status: 'up' },
                { id: 9, name: 'dev9', host: '10.0.0.9', status: 'up' },
              ],
            },
          ],
          ungrouped: [],
        },
      };
    if (m === 'POST' && url === '/api/connection-profiles/9/test') {
      const c = ((body as { credentials?: Record<string, unknown> }).credentials ?? {}) as Record<
        string,
        unknown
      >;
      return fields.every((f) => typeof c[f] === 'string' && c[f])
        ? { status: 200, body: ok }
        : gate(fields);
    }
    return undefined;
  };
}
const tests = (calls: Call[]) =>
  calls.filter((c) => c.method === 'POST' && c.url === '/api/connection-profiles/9/test');

function Harness({ k, start = true }: { k: (typeof KINDS)[number]; start?: boolean }) {
  return <Toggle k={k} start={start} />;
}
function Toggle({ k, start }: { k: (typeof KINDS)[number]; start: boolean }) {
  const [open, setOpen] = useState(start);
  return (
    <>
      <button type="button" data-testid="reopen" onClick={() => setOpen(true)}>
        reopen
      </button>
      {k.dialog(open, () => setOpen(false))}
    </>
  );
}
function wrap(node: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>{node}</AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.8.1] secret_required details', () => {
  it('reads the named fields; other errors are not the gate', () => {
    const e = new ApiError(422, 'secret_required', 'x', [
      { loc: ['body', 'credentials', 'password'], msg: 'required for this target' },
      { loc: ['body', 'credentials', 'token'], msg: 'required for this target' },
      { loc: ['body', 'credentials', 'weird'], msg: 'required for this target' },
    ] as never);
    expect(secretRequiredFields(e)).toEqual(['password', 'token']);
    expect(secretRequiredFields(new ApiError(422, 'validation_error', 'x', null))).toBeNull();
  });
});

describe.each(KINDS)('[1.8.1] stored-secret gate: $kind test dialog', (k) => {
  it('device outside the profile: 422 → explanation + write-only inputs → the retry sends the typed secrets', async () => {
    const calls = mockFetch(routes(k.fields, k.ok, 'en'));
    wrap(<Harness k={k} />);
    fireEvent.click(await screen.findByTestId(`${k.prefix}-run`));
    expect(await screen.findByTestId(`${k.prefix}-secret-required`)).toHaveTextContent(
      'This device does not use this profile, so the stored secret is not sent to it.',
    );
    // the raw server message is not shown as an error box
    expect(screen.queryByText('secret required for this target')).toBeNull();
    // no secret in the first request
    expect((tests(calls)[0].body as { credentials?: unknown }).credentials).toBeUndefined();
    const box = screen.getByTestId(`${k.prefix}-secrets`);
    for (const f of k.fields) {
      const input = within(box).getByTestId(`${k.prefix}-secret-${f}`) as HTMLInputElement;
      expect(input.type).toBe('password');
      expect(input.getAttribute('autocomplete')).toBe('off');
      expect(input.value).toBe('');
      expect(input.getAttribute('aria-invalid')).toBe('true');
    }
    expect(box).toHaveTextContent('Used for this test only; nothing is saved.');
    const typed: Record<string, string> = { password: SECRET, token: TOKEN };
    for (const f of k.fields)
      fireEvent.change(within(box).getByTestId(`${k.prefix}-secret-${f}`), {
        target: { value: typed[f] },
      });
    fireEvent.click(screen.getByTestId(`${k.prefix}-run`));
    await screen.findByTestId(`${k.prefix}-result`);
    expect(tests(calls)).toHaveLength(2);
    expect((tests(calls)[1].body as { credentials: unknown }).credentials).toEqual(
      Object.fromEntries(k.fields.map((f) => [f, typed[f]])),
    );
    // never in a URL, never echoed on the page
    expect(calls.some((c) => c.url.includes(SECRET))).toBe(false);
    expect(document.body.textContent).not.toContain(SECRET);
  });

  it('the typed secret is not kept after closing the dialog', async () => {
    const calls = mockFetch(routes(k.fields, k.ok, 'en'));
    wrap(<Harness k={k} />);
    fireEvent.click(await screen.findByTestId(`${k.prefix}-run`));
    const box = await screen.findByTestId(`${k.prefix}-secrets`);
    fireEvent.change(within(box).getByTestId(`${k.prefix}-secret-password`), {
      target: { value: SECRET },
    });
    // the footer's Close (the header has an icon button with the same name)
    fireEvent.click(screen.getAllByRole('button', { name: 'Close' }).at(-1)!);
    await waitFor(() => expect(screen.queryByTestId(`${k.prefix}-run`)).toBeNull());
    fireEvent.click(screen.getByTestId('reopen'));
    fireEvent.click(await screen.findByTestId(`${k.prefix}-run`));
    await waitFor(() => expect(tests(calls)).toHaveLength(2));
    // asked again from scratch: the input is empty and the request carried no secret
    const again = await screen.findByTestId(`${k.prefix}-secrets`);
    expect(
      (within(again).getByTestId(`${k.prefix}-secret-password`) as HTMLInputElement).value,
    ).toBe('');
    expect((tests(calls)[1].body as { credentials?: unknown }).credentials).toBeUndefined();
    expect(JSON.stringify(calls.map((c) => c.body))).not.toContain(SECRET);
  });

  it('another target: the named fields and the typed secret are dropped', async () => {
    const calls = mockFetch(routes(k.fields, k.ok, 'en'));
    wrap(<Harness k={k} />);
    fireEvent.click(await screen.findByTestId(`${k.prefix}-run`));
    const box = await screen.findByTestId(`${k.prefix}-secrets`);
    fireEvent.change(within(box).getByTestId(`${k.prefix}-secret-password`), {
      target: { value: SECRET },
    });
    fireEvent.click(screen.getByRole('radio', { name: 'An address' }));
    await waitFor(() => expect(screen.queryByTestId(`${k.prefix}-secrets`)).toBeNull());
    fireEvent.change(screen.getByTestId(`${k.prefix}-host`), {
      target: { value: 'other.example.test' },
    });
    fireEvent.click(screen.getByTestId(`${k.prefix}-run`));
    await waitFor(() => expect(tests(calls)).toHaveLength(2));
    expect((tests(calls)[1].body as { credentials?: unknown }).credentials).toBeUndefined();
    // a typed address: the host wording
    expect(await screen.findByTestId(`${k.prefix}-secret-required`)).toHaveTextContent(
      'The stored secret is not sent to a typed address.',
    );
  });

  it('typed address with a stored secret: asked up front, the first request carries it', async () => {
    // the server answers 422 unless every field the up-front path asks for is sent
    const calls = mockFetch(routes(k.upfront, k.ok, 'en', k.stored));
    wrap(<Harness k={k} />);
    await screen.findByTestId(`${k.prefix}-run`);
    // device mode: nothing asked before the server says so
    expect(screen.queryByTestId(`${k.prefix}-secrets`)).toBeNull();
    fireEvent.click(screen.getByRole('radio', { name: 'An address' }));
    const box = await screen.findByTestId(`${k.prefix}-secrets`);
    expect(screen.getByTestId(`${k.prefix}-secret-upfront`)).toHaveTextContent(
      'The stored secret is never sent to a typed address',
    );
    expect(screen.queryByTestId(`${k.prefix}-secret-required`)).toBeNull();
    expect(
      within(box)
        .getAllByTestId(new RegExp(`^${k.prefix}-secret-`))
        .map((x) => x.getAttribute('data-testid')),
    ).toEqual(k.upfront.map((f) => `${k.prefix}-secret-${f}`));
    const typed: Record<string, string> = { password: SECRET, token: TOKEN };
    for (const f of k.upfront) {
      const input = within(box).getByTestId(`${k.prefix}-secret-${f}`) as HTMLInputElement;
      expect(input.type).toBe('password');
      expect(input.value).toBe('');
      fireEvent.change(input, { target: { value: typed[f] } });
    }
    fireEvent.change(screen.getByTestId(`${k.prefix}-host`), {
      target: { value: 'other.example.test' },
    });
    fireEvent.click(screen.getByTestId(`${k.prefix}-run`));
    await screen.findByTestId(`${k.prefix}-result`);
    // one request, no failed round-trip first
    expect(tests(calls)).toHaveLength(1);
    expect((tests(calls)[0].body as { credentials: unknown }).credentials).toEqual(
      Object.fromEntries(k.upfront.map((f) => [f, typed[f]])),
    );
  });

  it('typed address, profile without a stored secret: nothing asked up front', async () => {
    const none = Object.fromEntries(
      Object.entries(k.stored).map(([key, v]) => [key, key.endsWith('_set') ? false : v]),
    );
    const calls = mockFetch(routes(k.upfront, k.ok, 'en', none));
    wrap(<Harness k={k} />);
    fireEvent.click(await screen.findByRole('radio', { name: 'An address' }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'GET' && c.url === '/api/connection-profiles/9')).toBe(
        true,
      ),
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId(`${k.prefix}-secrets`)).toBeNull();
  });

  it('Hebrew: the explanation and the field labels in Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes(k.fields, k.ok, 'he'));
    wrap(<Harness k={k} />);
    fireEvent.click(await screen.findByTestId(`${k.prefix}-run`));
    expect(await screen.findByTestId(`${k.prefix}-secret-required`)).toHaveTextContent(
      'ההתקן הזה אינו משתמש בפרופיל',
    );
    const box = screen.getByTestId(`${k.prefix}-secrets`);
    expect(box).toHaveTextContent('סוד לבדיקה הזו');
    expect(box).toHaveTextContent('סיסמה');
    if (k.fields.includes('token')) expect(box).toHaveTextContent('אסימון');
    expect(box).toHaveTextContent('משמש לבדיקה הזו בלבד; דבר לא נשמר.');
  });

  it('Hebrew: the up-front line for a typed address', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes(k.upfront, k.ok, 'he', k.stored));
    wrap(<Harness k={k} />);
    await screen.findByTestId(`${k.prefix}-run`);
    fireEvent.click(screen.getAllByRole('radio')[1]);
    expect(await screen.findByTestId(`${k.prefix}-secret-upfront`)).toHaveTextContent(
      'הסוד השמור אף פעם לא נשלח לכתובת שהוקלדה ידנית',
    );
  });
});
