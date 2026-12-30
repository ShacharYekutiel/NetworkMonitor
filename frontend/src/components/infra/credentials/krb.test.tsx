// [infra-S3] [infra-S5] [infra-S6] The network lead's Kerberos decision, mocked until B14's warning is
// confirmed: the FQDN hint where Kerberos is chosen (WinRM, db, psrp forms), and the bind dialog's
// warning `kerberos_short_hostname` (a `warnings` entry, the code or `{code}`) — said in the preview
// with the device's address, kept out of the generic English warnings list, and said again after the
// apply; never blocking; en / he.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../../i18n';
import type { BindingPreview } from '../../../api/infra';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { BindingsTab } from '../bindings/BindingsTab';
import { DbFields } from './DbFields';
import { dbFormFrom } from './dbForm';
import { PsrpFields } from './ExchangeFields';
import { hasKerberosShortHost, otherWarnings } from './KerberosHint';
import { psrpFormFrom } from './ldapForm';
import { WinrmFields } from './WinrmFields';
import { winrmFormFrom } from './winrmForm';

function routes(
  lang: 'en' | 'he' = 'en',
  over?: (m: string, url: string, body: unknown) => { status: number; body?: unknown } | undefined,
) {
  return mockFetch((m, url, body) => {
    const o = over?.(m, url, body);
    if (o) return o;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: {
          default_language: lang,
          features: { infra_servers: true, infra_applications: true },
        },
      };
    return undefined;
  });
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra] Kerberos short host name: pure', () => {
  it('the code as a string or {code}; other warnings kept', () => {
    expect(hasKerberosShortHost({ warnings: ['kerberos_short_hostname'] })).toBe(true);
    expect(
      hasKerberosShortHost({ warnings: [{ code: 'kerberos_short_hostname', device_id: 4 }] }),
    ).toBe(true);
    expect(hasKerberosShortHost({ warnings: ['something else'] })).toBe(false);
    expect(hasKerberosShortHost({})).toBe(false);
    expect(otherWarnings(['a line', 'kerberos_short_hostname', { code: 'x' }])).toEqual(['a line']);
  });
});

describe('[infra] Kerberos: the FQDN hint where Kerberos is chosen', () => {
  function W() {
    const [v, setV] = useState(winrmFormFrom(null));
    return (
      <WinrmFields
        value={v}
        onChange={setV}
        existing={null}
        protections={{ httpsOnly: true, ntlmAllowed: true }}
      />
    );
  }
  function D() {
    const [v, setV] = useState({ ...dbFormFrom(null) });
    return (
      <DbFields value={v} onChange={setV} existing={null} protections={{ ntlmAllowed: false }} />
    );
  }
  function P() {
    const [v, setV] = useState(psrpFormFrom(null));
    return <PsrpFields value={v} onChange={setV} existing={null} httpsOnly />;
  }
  const show = (n: React.ReactNode) => {
    routes();
    return render(<DashWrap>{n}</DashWrap>);
  };

  it('WinRM: only with Kerberos', () => {
    show(<W />);
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'kerberos' } });
    expect(screen.getByTestId('winrm-krb-fqdn')).toHaveTextContent(
      'Kerberos: register the device by its full DNS name (FQDN).',
    );
    fireEvent.change(screen.getByTestId('winrm-auth'), { target: { value: 'basic' } });
    expect(screen.queryByTestId('winrm-krb-fqdn')).toBeNull();
  });

  it('db (SQL Server): only with Kerberos', () => {
    show(<D />);
    expect(screen.queryByTestId('db-krb-fqdn')).toBeNull();
    fireEvent.change(screen.getByTestId('db-auth'), { target: { value: 'kerberos' } });
    expect(screen.getByTestId('db-krb-fqdn')).toHaveTextContent('(FQDN)');
  });

  it('psrp (Kerberos only): always; Hebrew', async () => {
    await i18n.changeLanguage('he');
    show(<P />);
    expect(screen.getByTestId('psrp-krb-fqdn')).toHaveTextContent(
      'Kerberos: רשמו את ההתקן לפי שם ה-DNS המלא שלו (FQDN).',
    );
  });
});

const preview = (warnings: unknown[]): BindingPreview =>
  ({
    template_id: 'windows_server',
    template_version: 1,
    params: {},
    detected_version: null,
    version_status: null,
    infra_kind_change: null,
    queries: [],
    sensors: [],
    sets: [],
    views: [],
    dashboards: [],
    collection_status_sensor: true,
    warnings,
    support: null,
    winrm: null,
  }) as unknown as BindingPreview;

function bindRoutes(lang: 'en' | 'he', created: unknown) {
  return routes(lang, (m, url, body) => {
    if (url === '/api/devices/8' && m === 'GET')
      return { status: 200, body: { id: 8, group_id: 4, name: 'web1', host: 'web1' } };
    if (url.startsWith('/api/devices/8/bindings') && m === 'GET')
      return { status: 200, body: { items: [] } };
    if (url === '/api/device-templates/windows_server')
      return {
        status: 200,
        body: {
          id: 'windows_server',
          name: 'Windows server',
          params: [],
          queries: [],
          views: [],
          instance_sets: [],
          sensors: [],
        },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: { items: [{ id: 'windows_server', name: 'Windows server', schema: 2 }] },
      };
    if (m === 'POST' && url === '/api/devices/8/bindings')
      return (body as { dry_run: boolean }).dry_run
        ? {
            status: 200,
            body: preview(['kerberos_short_hostname', 'An English line from the server.']),
          }
        : { status: 201, body: created };
    if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [], ungrouped: [] } };
    return undefined;
  });
}
async function previewAndApply() {
  render(
    <DashWrap>
      <BindingsTab deviceId={8} />
    </DashWrap>,
  );
  fireEvent.click(await screen.findByTestId('bind-open'));
  const dlg = await screen.findByTestId('bind-dialog');
  const sel = within(dlg).getByTestId('bind-template') as HTMLSelectElement;
  await waitFor(() => expect(sel.options.length).toBe(2));
  fireEvent.change(sel, { target: { value: 'windows_server' } });
  await waitFor(() =>
    expect((within(dlg).getByTestId('bind-preview-run') as HTMLButtonElement).disabled).toBe(false),
  );
  fireEvent.click(within(dlg).getByTestId('bind-preview-run'));
  await within(dlg).findByTestId('bind-preview');
  return dlg;
}

describe('[infra] Kerberos short host name in the bind dialog', () => {
  it('preview: the warning with the address, the code not listed raw; apply not blocked, then a toast', async () => {
    const calls: Call[] = bindRoutes('en', {
      id: 77,
      warnings: [{ code: 'kerberos_short_hostname' }],
    });
    const dlg = await previewAndApply();
    const n = await within(dlg).findByTestId('krb-short-host');
    expect(n).toHaveTextContent(
      "Kerberos needs the device's full DNS name (FQDN), but this device is registered as web1. Change its address",
    );
    expect(within(n).getByText('web1').tagName).toBe('BDI');
    expect(dlg).toHaveTextContent('An English line from the server.');
    expect(dlg).not.toHaveTextContent('kerberos_short_hostname');
    expect(within(dlg).getByTestId('bind-apply')).not.toBeDisabled();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() =>
      expect(
        calls.some((c) => c.method === 'POST' && !(c.body as { dry_run: boolean }).dry_run),
      ).toBe(true),
    );
    expect(
      await screen.findByText(
        /^Bound\. Kerberos needs the device's full DNS name: change “web1” to the FQDN/,
      ),
    ).toBeInTheDocument();
  });

  it('apply without the warning: no Kerberos toast', async () => {
    bindRoutes('en', { id: 77, warnings: [] });
    const dlg = await previewAndApply();
    fireEvent.click(within(dlg).getByTestId('bind-apply'));
    await waitFor(() => expect(screen.queryByTestId('bind-dialog')).toBeNull());
    expect(screen.queryByText(/^Bound\. Kerberos/)).toBeNull();
  });

  it('Hebrew', async () => {
    bindRoutes('he', { id: 77, warnings: ['kerberos_short_hostname'] });
    const dlg = await previewAndApply();
    await waitFor(() => expect(i18n.language).toBe('he'));
    expect(await within(dlg).findByTestId('krb-short-host')).toHaveTextContent(
      'Kerberos דורש את שם ה-DNS המלא של ההתקן (FQDN)',
    );
  });
});
