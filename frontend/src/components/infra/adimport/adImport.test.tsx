// [infra-S3] S3-F5: the AD computer import wizard (api.md § [infra-S3] `/api/discovery/ad-import/*`,
// architecture § IT.8.8) and the S3 rows of Settings (data-model § [infra-S3] Settings keys),
// contract-mocked: the request bodies built by the clicks, `secret_required` → the password field
// (and the password cleared for another DC), the capped line naming the setting, ambiguous rows
// never linkable, existing devices not offered, `ldap_error` reasons in he / en, OFF / viewer → no
// entry and no request; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { Settings } from '../../../api/types';
import type {
  AdImportItem,
  AdImportPreview,
  AdImportRequest,
  AdImportSources,
} from '../../../api/infraServers';
import { mockFetch, type Call } from '../../../test/v13';
import { DashWrap, dashRoutes, stubViewport } from '../../../test/dash';
import { clickWhenReady } from '../../../test/race';
import { InfraFeatureSection } from '../settings/InfraFeatureSection';
import { S3_LIMITS } from '../settings/InfraLimits';
// [1.11 stage G] the import opens from the Discovery page's "Add devices" card
import { AddDevicesCard } from '../../discovery/AddDevicesCard';
import {
  AD_FORM_DEFAULT,
  adActions,
  adImportBody,
  adOverrides,
  adRequest,
  adScopeErrors,
  adSecretRequired,
  adSource,
  adSourceErrors,
  type AdForm,
} from './adImport';
import { ApiError } from '../../../api/client';

const PW = 'Ad-Secret#7';
const CA = '-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----';
const SHA = 'ab'.repeat(32);
const item = (x: Partial<AdImportItem> & { guid: string; name: string }): AdImportItem => ({
  dns_host_name: `${x.name.toLowerCase()}.example.test`,
  os: 'Windows Server 2022 Standard',
  os_version: '10.0 (20348)',
  dn: `CN=${x.name},OU=Servers,DC=example,DC=test`,
  last_logon: '2026-12-01T08:00:00Z',
  match: null,
  ambiguous: false,
  proposed: 'create',
  ...x,
});
const ITEMS: AdImportItem[] = [
  item({ guid: 'g1', name: 'SRV01' }),
  item({
    guid: 'g2',
    name: 'SRV02',
    match: { device_id: 21, device_name: 'srv02', by: 'dns' },
    proposed: 'link',
  }),
  item({
    guid: 'g3',
    name: 'SRV03',
    match: { device_id: 22, device_name: 'srv03-a', by: 'name' },
    ambiguous: true,
    proposed: 'create',
  }),
  item({
    guid: 'g4',
    name: 'SRV04',
    match: { device_id: 23, device_name: 'srv04', by: 'dns' },
    proposed: 'existing',
  }),
];
const PREVIEW: AdImportPreview = {
  root_dn: 'DC=example,DC=test',
  items: ITEMS,
  total: 4,
  capped: false,
  cap: 5000,
  setting: 'infra_ad_import_max',
  skipped: { disabled: 2, stale: 1, not_server: 3 },
};
const PROFILES = {
  items: [
    { id: 5, kind: 'winrm', name: 'Win ro', description: '', credentials: { auth: 'kerberos' } },
    {
      id: 7,
      kind: 'winrm',
      name: 'Win CA',
      description: '',
      credentials: {
        auth: 'ntlm',
        ca_pem: '-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----',
      },
    },
    { id: 6, kind: 'winrm', name: 'Cert', description: '', credentials: { auth: 'certificate' } },
  ],
  total: 2,
  page: 1,
  page_size: 1000,
};
const TREE = {
  groups: [{ id: 3, name: 'Windows', children: [], devices: [] }],
  ungrouped: [],
};
const ROOT_OUS = [
  { dn: 'OU=Servers,DC=example,DC=test', name: 'Servers', children: true },
  { dn: 'OU=Workstations,DC=example,DC=test', name: 'Workstations', children: false },
];
const CHILD_OUS = [{ dn: 'OU=SQL,OU=Servers,DC=example,DC=test', name: 'SQL', children: false }];

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function setup(
  o: {
    lang?: 'en' | 'he';
    role?: 'admin' | 'viewer';
    on?: boolean;
    preview?: AdImportPreview;
    login?: Partial<AdImportSources['login_settings']>;
    ldapProfiles?: AdImportSources['ldap_profiles'];
  } = {},
  over?: Over,
): Call[] {
  const base = dashRoutes({ lang: o.lang, role: o.role }, (m, url, body) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url === '/api/discovery/ad-import/sources')
      return {
        status: 200,
        body: {
          login_settings: {
            available: false,
            reason: 'not_configured',
            domain: null,
            servers: [],
            servers_from_dns: false,
            security: 'ldaps',
            tls_verify: true,
            ...o.login,
          },
          ...(o.ldapProfiles ? { ldap_profiles: o.ldapProfiles } : {}),
        },
      };
    if (url.startsWith('/api/connection-profiles?')) return { status: 200, body: PROFILES };
    if (url.startsWith('/api/tree')) return { status: 200, body: TREE };
    if (url === '/api/device-templates')
      return {
        status: 200,
        body: {
          items: [
            { id: 'windows_server', name: { en: 'Windows server', he: 'שרת Windows' }, schema: 2 },
            { id: 'ping', name: 'Ping', schema: 1 },
          ],
        },
      };
    if (m === 'POST' && url === '/api/discovery/ad-import/ou-tree') {
      const parent = (body as { parent_dn?: string }).parent_dn;
      return {
        status: 200,
        body: { root_dn: 'DC=example,DC=test', items: parent ? CHILD_OUS : ROOT_OUS },
      };
    }
    if (m === 'POST' && url === '/api/discovery/ad-import/preview')
      return { status: 200, body: o.preview ?? PREVIEW };
    if (m === 'POST' && url === '/api/discovery/ad-import')
      return {
        status: 201,
        body: { created: 1, linked: 1, skipped: 1, bindings: { ok: 1, failed: 1 } },
      };
    return undefined;
  });
  return mockFetch((m, url, body) => {
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: o.lang ?? 'en',
          features: { infra_servers: o.on ?? true },
        },
      };
    return base(m, url, body);
  });
}
const show = () =>
  render(
    <DashWrap>
      <AddDevicesCard />
    </DashWrap>,
  );
const posts = (calls: Call[], path: string) =>
  calls.filter((c) => c.method === 'POST' && c.url === path);

async function toScope() {
  fireEvent.click(await screen.findByTestId('ad-import-open'));
  fireEvent.change(screen.getByTestId('ad-dc-host'), { target: { value: 'dc01.example.test' } });
  const profile = screen.getByTestId('ad-profile');
  await waitFor(() =>
    expect(within(profile).getByRole('option', { name: 'Win ro' })).toBeInTheDocument(),
  );
  fireEvent.change(profile, { target: { value: '5' } });
  fireEvent.click(screen.getByTestId('ad-next'));
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S3] S3-F5 AD import, pure', () => {
  const f = (x: Partial<AdForm> = {}): AdForm => ({
    ...AD_FORM_DEFAULT,
    dcHost: 'dc01.example.test',
    profileId: 5,
    baseDn: 'OU=Servers,DC=example,DC=test',
    ...x,
  });

  it('the request: defaults of the contract, the credential reference, the password only when typed', () => {
    expect(adRequest(f(), null)).toEqual({
      dc_host: 'dc01.example.test',
      tls: 'ldaps',
      credential: { profile_id: 5 },
      base_dn: 'OU=Servers,DC=example,DC=test',
      verify_tls: true,
      pinned_sha256: null,
      filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null },
    });
    const r = adRequest(
      f({ credKind: 'device', deviceId: 8, port: '3269', staleOn: false, nameRegex: ' ^SRV ' }),
      PW,
    ) as AdImportRequest;
    expect(r.credential).toEqual({ device_id: 8 });
    expect(r.port).toBe(3269);
    expect(r.password).toBe(PW);
    expect(r.filter).toMatchObject({ stale_days: null, name_regex: '^SRV' });
  });

  it('base DN optional (omitted = the domain root); the CA only when pasted; the tree never sends a base', () => {
    const r = adRequest(f({ baseDn: '  ', caPem: CA }), null) as AdImportRequest;
    expect('base_dn' in r).toBe(false);
    expect(r.ca_pem).toBe(CA);
    expect('ca_pem' in adRequest(f(), null)).toBe(false);
    expect('base_dn' in adSource(f(), null, false)).toBe(false);
    expect(adScopeErrors(f({ baseDn: '' }))).toEqual([]);
    expect(adSourceErrors(f({ caPem: 'not a pem' }))).toEqual(['caFormat']);
  });

  it('secret_required asks for the password only when it names ["body","password"]', () => {
    const e = (loc: unknown[]) =>
      new ApiError(422, 'secret_required', 'x', [{ loc, msg: 'x' }] as never);
    expect(adSecretRequired(e(['body', 'password']))).toBe(true);
    expect(adSecretRequired(e(['body', 'credentials', 'password']))).toBe(false);
    expect(adSecretRequired(new ApiError(422, 'secret_required', 'x', null))).toBe(false);
  });

  it('source errors: DC, credential, pin required with the check off', () => {
    expect(adSourceErrors({ ...AD_FORM_DEFAULT })).toEqual(['dcHost', 'credential']);
    expect(adSourceErrors(f({ verifyTls: false }))).toEqual(['pinRequired']);
    expect(adSourceErrors(f({ verifyTls: false, pin: 'AB:'.repeat(32) }))).toEqual([]);
    expect(adSourceErrors(f({ pin: 'xyz' }))).toEqual(['pinFormat']);
  });

  it('actions: ambiguous never linkable, existing not offered; overrides only the changed rows', () => {
    expect(adActions(ITEMS[0])).toEqual(['create', 'skip']);
    expect(adActions(ITEMS[1])).toEqual(['link', 'create', 'skip']);
    expect(adActions(ITEMS[2])).not.toContain('link');
    expect(adActions(ITEMS[3])).toEqual([]);
    expect(adOverrides(ITEMS, { g1: 'create', g2: 'skip', g3: 'link', g4: 'create' })).toEqual({
      g2: 'skip',
    });
    const body = adImportBody(f(), null, 3, ['a', 'b'], ITEMS, { g1: 'skip' });
    expect(body).toMatchObject({ group_id: 3, templates: ['a', 'b'], overrides: { g1: 'skip' } });
    expect('overrides' in adImportBody(f(), null, 3, [], ITEMS, {})).toBe(false);
  });
});

describe('[infra-S3] S3-F5 AD import wizard', () => {
  it('OFF: no entry and no request of the import', async () => {
    const calls = setup({ on: false });
    show();
    await waitFor(() =>
      expect(calls.some((c) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await act(async () => {});
    expect(screen.queryByTestId('ad-import-open')).toBeNull();
    expect(
      calls.some(
        (c) => c.url.includes('ad-import') || c.url.startsWith('/api/connection-profiles'),
      ),
    ).toBe(false);
  });

  it('viewer: no entry (no actions)', async () => {
    const calls = setup({ role: 'viewer' });
    show();
    await waitFor(() => expect(calls.some((c) => c.url.startsWith('/api/auth/me'))).toBe(true));
    await act(async () => {});
    expect(screen.queryByTestId('ad-import-open')).toBeNull();
  });

  it('the whole flow: OU tree, preview with per-row actions, import body, result', async () => {
    const calls = setup();
    show();
    await toScope();
    // only profiles with a user name and password are offered
    await waitFor(() => expect(posts(calls, '/api/discovery/ad-import/ou-tree')).toHaveLength(1));
    expect(posts(calls, '/api/discovery/ad-import/ou-tree')[0].body).toEqual({
      dc_host: 'dc01.example.test',
      tls: 'ldaps',
      credential: { profile_id: 5 },
      verify_tls: true,
      pinned_sha256: null,
    });
    // the domain root the server resolved (RootDSE), shown with the optional base DN
    expect(await screen.findByTestId('ad-root-dn')).toHaveTextContent(
      'Domain root: DC=example,DC=test',
    );
    const ous = await screen.findAllByTestId('ad-ou');
    fireEvent.click(within(ous[0]).getByTestId('ad-ou-toggle'));
    await waitFor(() => expect(posts(calls, '/api/discovery/ad-import/ou-tree')).toHaveLength(2));
    expect(posts(calls, '/api/discovery/ad-import/ou-tree')[1].body).toMatchObject({
      parent_dn: 'OU=Servers,DC=example,DC=test',
    });
    fireEvent.click(await screen.findByText('SQL'));
    expect(screen.getByTestId('ad-base-dn')).toHaveValue('OU=SQL,OU=Servers,DC=example,DC=test');
    fireEvent.click(screen.getByLabelText('Skip disabled computer accounts'));
    fireEvent.change(screen.getByTestId('ad-stale-days'), { target: { value: '30' } });
    fireEvent.click(screen.getByTestId('ad-preview-run'));
    await screen.findByTestId('ad-preview');
    expect(posts(calls, '/api/discovery/ad-import/preview')[0].body).toMatchObject({
      base_dn: 'OU=SQL,OU=Servers,DC=example,DC=test',
      filter: { server_os_only: true, skip_disabled: false, stale_days: 30, name_regex: null },
    });
    expect(screen.getByTestId('ad-preview-counts')).toHaveTextContent(
      '4 computers found · left out: 2 disabled, 1 stale, 3 not servers',
    );
    expect(screen.queryByTestId('ad-capped')).toBeNull();
    expect(screen.getByTestId('ad-preview-base')).toHaveTextContent(
      'Searched under: OU=SQL,OU=Servers,DC=example,DC=test',
    );
    const rows = screen.getAllByTestId('ad-row');
    // ambiguous: no link option, the warning shown
    const amb = rows.find((r) => r.dataset.guid === 'g3')!;
    expect(within(amb).getByTestId('ad-ambiguous')).toBeInTheDocument();
    expect(
      within(within(amb).getByTestId('ad-action')).queryByRole('option', {
        name: 'Link to the existing device',
      }),
    ).toBeNull();
    // existing: no action
    const ex = rows.find((r) => r.dataset.guid === 'g4')!;
    expect(within(ex).queryByTestId('ad-action')).toBeNull();
    expect(within(ex).getByTestId('ad-existing')).toBeInTheDocument();
    // the unique match proposes the link; change it to skip
    const linked = rows.find((r) => r.dataset.guid === 'g2')!;
    expect(within(linked).getByTestId('ad-action')).toHaveValue('link');
    fireEvent.change(within(linked).getByTestId('ad-action'), { target: { value: 'skip' } });
    fireEvent.click(screen.getByTestId('ad-next'));
    // import step: group required, templates
    const imp = screen.getByTestId('ad-import-run') as HTMLButtonElement;
    expect(imp.disabled).toBe(true);
    expect(imp).toHaveTextContent('Import 2 computers');
    await waitFor(() =>
      expect(
        within(screen.getByTestId('ad-group')).getByRole('option', { name: /Windows/ }),
      ).toBeInTheDocument(),
    );
    fireEvent.change(within(screen.getByTestId('ad-group')).getByRole('combobox'), {
      target: { value: '3' },
    });
    fireEvent.click(await screen.findByLabelText('Windows server'));
    fireEvent.click(screen.getByTestId('ad-import-run'));
    await screen.findByTestId('ad-result');
    const body = posts(calls, '/api/discovery/ad-import')[0].body as Record<string, unknown>;
    expect(body).toMatchObject({
      dc_host: 'dc01.example.test',
      base_dn: 'OU=SQL,OU=Servers,DC=example,DC=test',
      group_id: 3,
      templates: ['windows_server'],
      overrides: { g2: 'skip' },
    });
    expect('password' in body).toBe(false);
    expect(screen.getByTestId('ad-result-bindings')).toHaveTextContent(
      'Template bindings: 1 applied, 1 failed',
    );
  });

  it('secret_required → the password field; the retry carries it; another DC clears it', async () => {
    let n = 0;
    const calls = setup({}, (m, url, body) => {
      if (
        m === 'POST' &&
        url === '/api/discovery/ad-import/ou-tree' &&
        !(body as { password?: string }).password
      ) {
        n++;
        return {
          status: 422,
          body: {
            error: {
              code: 'secret_required',
              message: 'secret required',
              details: [{ loc: ['body', 'password'], msg: 'enter the password' }],
            },
          },
        };
      }
      return undefined;
    });
    show();
    await toScope();
    const field = await screen.findByTestId('ad-password');
    expect(n).toBe(1);
    expect(field).toHaveAttribute('type', 'password');
    expect(field).toHaveValue('');
    expect((screen.getByTestId('ad-preview-run') as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(field, { target: { value: PW } });
    fireEvent.click(screen.getByTestId('ad-ou-reload'));
    await screen.findByTestId('ad-ou-tree');
    const ok = posts(calls, '/api/discovery/ad-import/ou-tree').at(-1)!;
    expect((ok.body as { password: string }).password).toBe(PW);
    expect(document.body.textContent).not.toContain(PW);
    // back to the source: another DC → the password is gone, not sent there
    fireEvent.click(screen.getByTestId('ad-back'));
    fireEvent.change(screen.getByTestId('ad-dc-host'), { target: { value: 'dc02.example.test' } });
    expect(screen.queryByTestId('ad-password')).toBeNull();
    fireEvent.click(screen.getByTestId('ad-next'));
    await screen.findByTestId('ad-password');
    const last = posts(calls, '/api/discovery/ad-import/ou-tree').at(-1)!;
    expect(last.body).toMatchObject({ dc_host: 'dc02.example.test' });
    expect('password' in (last.body as object)).toBe(false);
  });

  it('capped: says so with the counts and links the setting to raise', async () => {
    setup({ preview: { ...PREVIEW, capped: true, total: 7342, cap: 4 } });
    show();
    await toScope();
    fireEvent.change(screen.getByTestId('ad-base-dn'), {
      target: { value: 'DC=example,DC=test' },
    });
    fireEvent.click(screen.getByTestId('ad-preview-run'));
    const cap = await screen.findByTestId('ad-capped');
    expect(cap).toHaveTextContent(
      'Showing 4 of 7,342 computers (the preview limit is 4). Narrow the OU or the filter.',
    );
    const link = within(cap).getByTestId('ad-capped-setting');
    expect(link).toHaveTextContent('AD import preview limit');
    expect(link).toHaveAttribute('href', '/settings?tab=features#infra-limit-infra_ad_import_max');
  });

  it('ldap_error: the step and the server reason in the viewer language (Hebrew)', async () => {
    setup({ lang: 'he' }, (m, url) =>
      m === 'POST' && url === '/api/discovery/ad-import/ou-tree'
        ? {
            status: 502,
            body: {
              error: {
                code: 'ldap_error',
                message: 'bind failed',
                details: [
                  {
                    step: 'bind',
                    reason: 'invalid_credentials',
                    message_l10n: {
                      en: 'Wrong user name or password.',
                      he: 'שם משתמש או סיסמה שגויים.',
                    },
                  },
                ],
              },
            },
          }
        : undefined,
    );
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    await toScope();
    const err = await screen.findByTestId('ad-ldap-error');
    expect(err).toHaveAttribute('data-step', 'bind');
    expect(err).toHaveTextContent('כניסה: שם משתמש או סיסמה שגויים.');
  });

  it('the Next click right as the preview arrives takes the answered rows (clickWhenReady)', async () => {
    setup();
    show();
    await toScope();
    fireEvent.change(screen.getByTestId('ad-base-dn'), { target: { value: 'DC=example,DC=test' } });
    const done = clickWhenReady(
      () => !!screen.queryByTestId('ad-preview'),
      () => screen.getByTestId('ad-next'),
    );
    fireEvent.click(screen.getByTestId('ad-preview-run'));
    await done;
    await waitFor(() =>
      expect(screen.getByTestId('ad-import-summary')).toHaveTextContent(
        'Computers to add or link: 3',
      ),
    );
  });

  it('tls failure: the reason, the FQDN hint and the pin offer; pinning turns the check off for the retry', async () => {
    let fail = true;
    const calls = setup({}, (m, url, body) => {
      if (m === 'POST' && url === '/api/discovery/ad-import/ou-tree' && fail) {
        if ((body as { pinned_sha256?: string | null }).pinned_sha256) {
          fail = false;
          return undefined;
        }
        return {
          status: 502,
          body: {
            error: {
              code: 'ldap_error',
              message: 'tls',
              details: [
                {
                  step: 'tls',
                  reason: 'tls',
                  message_l10n: {
                    en: 'The certificate was not trusted.',
                    he: 'התעודה אינה מהימנה.',
                  },
                  certificate_sha256: SHA,
                },
              ],
            },
          },
        };
      }
      return undefined;
    });
    show();
    await toScope();
    const err = await screen.findByTestId('ad-ldap-error');
    expect(err).toHaveAttribute('data-step', 'tls');
    expect(err).toHaveTextContent(
      "Encryption: The certificate was not trusted. Connect by the domain controller's full DNS name",
    );
    expect(screen.getByTestId('ad-cert')).toHaveTextContent(SHA);
    fireEvent.click(screen.getByTestId('ad-pin'));
    expect(screen.getByTestId('ad-pinned-retry')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('ad-ou-reload'));
    await screen.findByTestId('ad-ou-tree');
    expect(posts(calls, '/api/discovery/ad-import/ou-tree').at(-1)!.body).toMatchObject({
      verify_tls: false,
      pinned_sha256: SHA,
    });
  });

  it('rootdse step is named; another secret_required location does not ask for the password', async () => {
    setup({}, (m, url) =>
      m === 'POST' && url === '/api/discovery/ad-import/ou-tree'
        ? {
            status: 502,
            body: {
              error: {
                code: 'ldap_error',
                message: 'rootdse',
                details: [{ step: 'rootdse', reason: 'no_naming_context', message_l10n: null }],
              },
            },
          }
        : m === 'POST' && url === '/api/discovery/ad-import/preview'
          ? {
              status: 422,
              body: {
                error: {
                  code: 'secret_required',
                  message: 'secret required',
                  details: [{ loc: ['body', 'credentials', 'password'], msg: 'x' }],
                },
              },
            }
          : undefined,
    );
    show();
    await toScope();
    const err = await screen.findByTestId('ad-ldap-error');
    expect(err).toHaveTextContent('Domain root: The directory could not be read.');
    fireEvent.click(screen.getByTestId('ad-preview-run'));
    await waitFor(() => expect(screen.queryByTestId('ad-ldap-error')).toBeInTheDocument());
    await act(async () => {});
    expect(screen.queryByTestId('ad-password')).toBeNull();
  });

  it('CA: the inherited hint for a credential with its own CA; a pasted CA goes with the request', async () => {
    const calls = setup();
    show();
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    fireEvent.change(screen.getByTestId('ad-dc-host'), { target: { value: 'dc01.example.test' } });
    const profile = screen.getByTestId('ad-profile');
    await waitFor(() =>
      expect(within(profile).getByRole('option', { name: 'Win CA' })).toBeInTheDocument(),
    );
    fireEvent.change(profile, { target: { value: '7' } });
    expect(screen.getByTestId('ad-ca-inherited')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('ad-ca'), { target: { value: CA } });
    expect(screen.queryByTestId('ad-ca-inherited')).toBeNull();
    fireEvent.click(screen.getByTestId('ad-next'));
    await waitFor(() => expect(posts(calls, '/api/discovery/ad-import/ou-tree')).toHaveLength(1));
    expect(posts(calls, '/api/discovery/ad-import/ou-tree')[0].body).toMatchObject({
      credential: { profile_id: 7 },
      ca_pem: CA,
    });
  });

  it('Hebrew at phone width: the wizard in Hebrew, names and DNs LTR', async () => {
    stubViewport(390);
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    expect(screen.getByText('ייבוא מחשבים מ-Active Directory')).toBeInTheDocument();
    expect(screen.getByTestId('ad-steps')).toHaveTextContent('בקר תחום');
    expect(screen.getByTestId('ad-dc-host')).toHaveAttribute('dir', 'ltr');
    expect(screen.getByText('LDAP לא מוצפן אינו בשימוש לעולם.')).toBeInTheDocument();
  });
});

describe('[infra-S3] S3-F5 AD login settings as the source (18fe6ab)', () => {
  const LOGIN = {
    available: true,
    reason: null,
    domain: 'example.test',
    servers: ['dc01.example.test', 'dc02.example.test'],
    security: 'ldaps' as const,
    tls_verify: true,
  };
  async function toScopeLogin() {
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    const radio = (await screen.findByTestId('ad-source-login')) as HTMLInputElement;
    await waitFor(() => expect(radio.disabled).toBe(false));
    fireEvent.click(radio);
  }

  it('pure: only base_dn and filter are sent; nothing of the connection; no source errors', () => {
    const f = {
      ...AD_FORM_DEFAULT,
      source: 'login_settings' as const,
      baseDn: 'OU=S,DC=x',
      dcHost: 'typed',
      profileId: 5,
      caPem: CA,
    };
    expect(adSource(f, PW)).toEqual({ source: 'login_settings', base_dn: 'OU=S,DC=x' });
    expect(adSource(f, PW, false)).toEqual({ source: 'login_settings' });
    expect(adSourceErrors({ ...f, dcHost: '' })).toEqual([]);
    expect(adRequest(f, PW)).toEqual({
      source: 'login_settings',
      base_dn: 'OU=S,DC=x',
      filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null },
    });
  });

  it('unavailable: the choice is disabled with its reason', async () => {
    setup({ login: { available: false, reason: 'password_unreadable' } });
    show();
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    const reason = await screen.findByTestId('ad-source-login-reason');
    expect(reason).toHaveAttribute('data-reason', 'password_unreadable');
    expect(reason).toHaveTextContent(
      'Not available: the stored password of the AD login settings cannot be read',
    );
    expect((screen.getByTestId('ad-source-login') as HTMLInputElement).disabled).toBe(true);
  });

  it('available: no connection fields, the domain and servers read-only; the bodies carry only source / base / filter', async () => {
    const calls = setup({ login: LOGIN });
    show();
    await toScopeLogin();
    for (const id of ['ad-dc-host', 'ad-port', 'ad-profile', 'ad-pin', 'ad-ca', 'ad-password'])
      expect(screen.queryByTestId(id)).toBeNull();
    const info = screen.getByTestId('ad-ls-info');
    expect(info).toHaveTextContent('example.test');
    expect(within(info).getByTestId('ad-ls-servers')).toHaveTextContent(
      'dc01.example.test, dc02.example.test',
    );
    fireEvent.click(screen.getByTestId('ad-next'));
    await waitFor(() => expect(posts(calls, '/api/discovery/ad-import/ou-tree')).toHaveLength(1));
    expect(posts(calls, '/api/discovery/ad-import/ou-tree')[0].body).toEqual({
      source: 'login_settings',
    });
    fireEvent.change(screen.getByTestId('ad-base-dn'), {
      target: { value: 'OU=Servers,DC=example,DC=test' },
    });
    fireEvent.click(screen.getByTestId('ad-preview-run'));
    await screen.findByTestId('ad-preview');
    expect(posts(calls, '/api/discovery/ad-import/preview')[0].body).toEqual({
      source: 'login_settings',
      base_dn: 'OU=Servers,DC=example,DC=test',
      filter: { server_os_only: true, skip_disabled: true, stale_days: 90, name_regex: null },
    });
  });

  it('servers from DNS are said so', async () => {
    setup({ login: { ...LOGIN, servers: [], servers_from_dns: true } });
    show();
    await toScopeLogin();
    expect(screen.getByTestId('ad-ls-servers')).toHaveTextContent(
      'Domain controllers of example.test (from DNS)',
    );
  });

  it('a TLS failure (login_settings_tls) points to Settings › Active Directory; no pin offer', async () => {
    setup({ login: LOGIN }, (m, url) =>
      m === 'POST' && url === '/api/discovery/ad-import/ou-tree'
        ? {
            status: 502,
            body: {
              error: {
                code: 'ldap_error',
                message: 'tls',
                details: [
                  {
                    step: 'tls',
                    reason: 'login_settings_tls',
                    message_l10n: null,
                    certificate_sha256: SHA,
                  },
                ],
              },
            },
          }
        : undefined,
    );
    show();
    await toScopeLogin();
    fireEvent.click(screen.getByTestId('ad-next'));
    const err = await screen.findByTestId('ad-ldap-error');
    expect(err).toHaveAttribute('data-reason', 'login_settings_tls');
    expect(within(err).getByTestId('ad-ls-settings-link')).toHaveAttribute(
      'href',
      '/settings?tab=ldap',
    );
    expect(screen.queryByTestId('ad-cert')).toBeNull();
  });

  it('409 login_settings_unavailable shows its reason (Hebrew)', async () => {
    setup({ lang: 'he', login: LOGIN }, (m, url) =>
      m === 'POST' && url === '/api/discovery/ad-import/ou-tree'
        ? {
            status: 409,
            body: {
              error: {
                code: 'login_settings_unavailable',
                message: 'unavailable',
                details: [{ reason: 'not_configured' }],
              },
            },
          }
        : undefined,
    );
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    await toScopeLogin();
    fireEvent.click(screen.getByTestId('ad-next'));
    const u = await screen.findByTestId('ad-login-unavailable');
    expect(u).toHaveAttribute('data-reason', 'not_configured');
    expect(u).toHaveTextContent(
      'לא ניתן להשתמש בהגדרות הכניסה ל-AD: הגדרות הכניסה ל-AD אינן שלמות',
    );
  });
});

describe('[infra-S3] S3-F5 settings rows', () => {
  const S3_KEYS = {
    infra_winrm_https_only: true,
    infra_ntlm_allowed: false,
    infra_winrm_block_excess_privileges: true,
    infra_winrm_max_envelope_bytes: 512_000,
    infra_winrm_max_elements: 100,
    infra_winrm_privilege_check_interval_s: 86_400,
    infra_eventlog_lookback_s: 900,
    infra_ad_import_page_size: 500,
    infra_ad_import_max: 5000,
    infra_param_list_max_items: 64,
    infra_cluster_node_retry_s: 300,
    infra_winrm_perf_timeout_s: 60,
    infra_collect_threads_winrm: null,
    settings_automatic: {
      infra_collect_concurrency: { value: 64, active: true },
      infra_write_batch_max: { value: 500, active: true },
      infra_collect_threads_winrm: { value: 4, active: true },
    },
    // reused by the Windows line
    infra_forecast_window_days: 14,
    infra_vendor_events_max_per_poll: 100,
    // vSphere only: not shown with servers alone
    infra_vsphere_update_interval_s: 15,
  };
  const limitRow = (key: string) =>
    document.querySelector(`[data-limit="${key}"]`) as HTMLElement | null;
  const showSettings = (s: object) =>
    render(
      <DashWrap>
        <InfraFeatureSection settings={s as Settings} />
      </DashWrap>,
    );
  function setupSettings(lang: 'en' | 'he' = 'en') {
    return mockFetch(
      dashRoutes({ lang }, (m, url, body) =>
        m === 'PUT' && url === '/api/settings' ? { status: 200, body: body as object } : undefined,
      ),
    );
  }

  // [1.11 stage D] no area switch: the S3 limits show while infrastructure is in use and the server
  // has them; the S3 protections are among the 8 of GET /api/infra/protections (InfraProtections.test.tsx)
  it('not in use: no S3 row', async () => {
    setupSettings();
    showSettings({ ...S3_KEYS });
    await new Promise((r) => setTimeout(r, 20));
    for (const l of S3_LIMITS) expect(limitRow(l.key)).toBeNull();
  });

  it('in use: the S3 / S4 limits and the reused keys; an older server without them shows none', () => {
    setupSettings();
    const { unmount } = showSettings({ feature_infra_servers_enabled: true, ...S3_KEYS });
    for (const l of S3_LIMITS) expect(limitRow(l.key)).not.toBeNull();
    expect(limitRow('infra_forecast_window_days')).not.toBeNull();
    expect(limitRow('infra_vendor_events_max_per_poll')).not.toBeNull();
    expect(limitRow('infra_collect_threads_winrm')).toHaveAttribute('data-automatic', 'true');
    unmount();
    showSettings({ feature_infra_servers_enabled: true });
    for (const l of S3_LIMITS) expect(limitRow(l.key)).toBeNull();
  });

  it('a limit is saved through PUT /api/settings; the range is checked', async () => {
    const calls = setupSettings();
    showSettings({ feature_infra_servers_enabled: true, ...S3_KEYS });
    const input = within(limitRow('infra_ad_import_max')!).getByRole('spinbutton');
    fireEvent.change(input, { target: { value: '50' } });
    expect(within(limitRow('infra_ad_import_max')!).getByTestId('limit-error')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: '20000' } });
    fireEvent.click(screen.getByTestId('limits-save'));
    await waitFor(() =>
      expect(calls.filter((c) => c.method === 'PUT').at(-1)?.body).toEqual({
        infra_ad_import_max: 20000,
      }),
    );
  });

  it('Hebrew: names and reasons of the S3 rows', async () => {
    setupSettings('he');
    await i18n.changeLanguage('he');
    showSettings({ feature_infra_servers_enabled: true, ...S3_KEYS });
    expect(limitRow('infra_ad_import_max')).toHaveTextContent('מגבלת התצוגה המקדימה של ייבוא מ-AD');
    for (const l of S3_LIMITS)
      expect(limitRow(l.key)!.textContent).not.toMatch(/limits\.(name|why)\./);
  });
});

describe('[1.11 stage G] an LDAP connection of the one list as the source', () => {
  const LP = [
    {
      id: 21,
      name: 'Example directory',
      source: 'credential' as const,
      hosts: ['dc01.example.test'],
      domain: null,
      security: 'ldaps',
    },
    {
      id: 22,
      name: 'By DNS',
      source: 'credential' as const,
      hosts: [],
      domain: 'example.test',
      security: 'starttls',
    },
  ];

  it('pure: only the profile, base_dn and filter are sent; the profile is the only source error', () => {
    const f = {
      ...AD_FORM_DEFAULT,
      source: 'ldap_profile' as const,
      ldapProfileId: 21,
      baseDn: 'OU=S,DC=x',
      dcHost: 'typed',
      profileId: 5,
      caPem: CA,
      pin: 'a'.repeat(64),
    };
    expect(adSource(f, PW)).toEqual({
      source: 'ldap_profile',
      credential: { profile_id: 21 },
      base_dn: 'OU=S,DC=x',
    });
    expect(adSource(f, PW, false)).toEqual({
      source: 'ldap_profile',
      credential: { profile_id: 21 },
    });
    expect(adSourceErrors({ ...f, dcHost: '' })).toEqual([]);
    expect(adSourceErrors({ ...f, ldapProfileId: null })).toEqual(['credential']);
  });

  it('offered first and picked when one exists; no connection field; the body names the profile only', async () => {
    const calls = setup({ ldapProfiles: LP }, (m, url) =>
      m === 'POST' && url === '/api/discovery/ad-import/ou-tree'
        ? { status: 200, body: { root_dn: 'DC=example,DC=test', items: ROOT_OUS } }
        : undefined,
    );
    show();
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    const radio = (await screen.findByTestId('ad-source-profile')) as HTMLInputElement;
    await waitFor(() => expect(radio.checked).toBe(true));
    for (const id of ['ad-dc-host', 'ad-port', 'ad-profile', 'ad-pin', 'ad-ca', 'ad-password'])
      expect(screen.queryByTestId(id)).toBeNull();
    expect(screen.getByTestId('ad-ldap-profile-servers')).toHaveTextContent('dc01.example.test');
    fireEvent.change(screen.getByTestId('ad-ldap-profile-select'), { target: { value: '22' } });
    expect(screen.getByTestId('ad-ldap-profile-servers')).toHaveTextContent('example.test');
    fireEvent.click(screen.getByTestId('ad-next'));
    await waitFor(() => expect(posts(calls, '/api/discovery/ad-import/ou-tree')).toHaveLength(1));
    expect(posts(calls, '/api/discovery/ad-import/ou-tree')[0].body).toEqual({
      source: 'ldap_profile',
      credential: { profile_id: 22 },
    });
  });

  it('none in the list: the choice is disabled and says where to add one; the 1.10 choice is the start', async () => {
    setup({ ldapProfiles: [] });
    show();
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    const radio = (await screen.findByTestId('ad-source-profile')) as HTMLInputElement;
    expect(radio.disabled).toBe(true);
    expect(screen.getByTestId('ad-source-profile-none')).toHaveTextContent(
      'Settings › Connection profiles',
    );
    expect((screen.getByTestId('ad-source-credential') as HTMLInputElement).checked).toBe(true);
    expect(screen.getByTestId('ad-dc-host')).toBeInTheDocument();
  });

  it('an older server (no ldap_profiles): the 1.10 choices, unchanged', async () => {
    setup();
    show();
    fireEvent.click(await screen.findByTestId('ad-import-open'));
    await screen.findByTestId('ad-source-credential');
    expect(screen.queryByTestId('ad-source-profile')).toBeNull();
    expect(screen.getByTestId('ad-source')).toHaveTextContent("The AD login settings' connection");
  });
});
