// [1.10.0] owner item 3: a connection failure's plain cause + "What to check" hints are shown in
// the error box (connection-profile SNMP / SSH Test, channel and SMTP Tests), in an infra Test's
// failed step, in a sensor check result, in the LDAP test, in en and he.
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../i18n';
import { ApiError } from '../api/client';
import type { CheckResult, LdapTestResult, NetHint } from '../api/types';
import { CheckResultView } from './CheckResultView';
import { LdapTestView } from './features/LdapSettings';
import { TestSteps } from './infra/credentials/HttpApiTestDialog';
import { NetCause } from './NetCause';
import { HINT_VALUE_KEYS } from './HintItem';
import { ErrorBox } from './ui';

const CA: NetHint = {
  code: 'net_tls_ca',
  text: 'server text',
  values: { host: 'vc.corp.example', port: '443' },
};
const DNS: NetHint = { code: 'net_dns', text: 'server text', values: { host: 'nohost.invalid' } };

describe('NetCause', () => {
  it('en: the cause, the hint in the client text, the values to compare (LTR)', async () => {
    await i18n.changeLanguage('en');
    render(<NetCause cause="tls_untrusted" hints={[CA]} />);
    const box = screen.getByTestId('net-cause');
    expect(box.dataset.cause).toBe('tls_untrusted');
    expect(box.textContent).toContain("Cause: The server's certificate is not trusted");
    expect(box.textContent).toContain('What to check');
    const hint = box.querySelector('[data-hint="net_tls_ca"]')!;
    expect(hint.textContent).toContain('deploy/certs');
    expect(hint.textContent).not.toContain('server text');
    const v = hint.querySelector('[data-value="host"]')!;
    expect(v.textContent).toBe('vc.corp.example');
    expect(v.getAttribute('dir')).toBe('ltr');
  });

  it('he: Hebrew cause and hint, the values kept as they are', async () => {
    await i18n.changeLanguage('he');
    render(<NetCause cause="dns" hints={[DNS]} />);
    const box = screen.getByTestId('net-cause');
    expect(box.textContent).toContain('הסיבה: לא ניתן לתרגם את השם לכתובת (DNS)');
    expect(box.textContent).toContain('מה לבדוק');
    expect(box.querySelector('[data-hint="net_dns"]')!.textContent).toContain('שרתי ה-DNS');
    expect(box.querySelector('[data-value="host"]')!.textContent).toBe('nohost.invalid');
    await i18n.changeLanguage('en');
  });

  it("the values are named in the reader's language, never by their raw key (owner test 16)", async () => {
    for (const [lng, host, port] of [
      ['he', 'שם השרת', 'פורט'],
      ['en', 'Server name', 'Port'],
    ] as const) {
      await i18n.changeLanguage(lng);
      const { unmount } = render(<NetCause cause="tls_untrusted" hints={[CA]} />);
      const box = screen.getByTestId('net-cause');
      const labels = [...box.querySelectorAll('dt')].map((d) => d.textContent);
      expect(labels).toEqual([host, port]);
      for (const raw of ['host', 'port']) expect(labels).not.toContain(raw);
      expect(box.querySelector('[data-value="host"]')!.textContent).toBe('vc.corp.example');
      unmount();
    }
    // a key the client has no label for: its value alone, the key never shown
    await i18n.changeLanguage('he');
    render(
      <NetCause
        cause="dns"
        hints={[{ code: 'net_dns', text: 'x', values: { brand_new_key: 'v1' } }]}
      />,
    );
    const box = screen.getByTestId('net-cause');
    expect(box.querySelector('[data-value="brand_new_key"]')!.textContent).toBe('v1');
    expect(box.textContent).not.toContain('brand_new_key');
    await i18n.changeLanguage('en');
  });

  it('every hint value key the server sends has a label in en and he', () => {
    // the placeholders of the backend hint tables (aws/errors.py HINT_TEXTS, aws/flowlogs/
    // testsrc.py HINTS, cloud/testacct.py HINTS) and the netcause values (host, port);
    // backend/tests/test_hint_value_labels.py checks this list against the backend tables
    const keys = HINT_VALUE_KEYS;
    for (const lng of ['en', 'he']) {
      const labels = i18n.getResourceBundle(lng, 'translation').aws.test.valueLabel as Record<
        string,
        string
      >;
      for (const k of keys) {
        expect(labels[k], `${lng} aws.test.valueLabel.${k}`).toBeTruthy();
        expect(labels[k]).not.toBe(k);
      }
    }
  });

  it('nothing without a cause or hints; an unknown code falls back to the server text', () => {
    const { container } = render(<NetCause cause={null} hints={[]} />);
    expect(container.textContent).toBe('');
    render(
      <NetCause cause="new_cause" hints={[{ code: 'net_new', text: 'as sent', values: {} }]} />,
    );
    expect(screen.getByTestId('net-cause').textContent).toContain('new_cause');
    expect(screen.getByTestId('net-cause').textContent).toContain('as sent');
  });
});

describe('where connection failures are shown', () => {
  it('the error box: an API error with cause + hints', async () => {
    await i18n.changeLanguage('en');
    const e = new ApiError(502, 'snmp_error', 'SNMP test failed: Cannot resolve', null, 'dns', [
      DNS,
    ]);
    render(<ErrorBox error={e} />);
    const box = screen.getByRole('alert');
    expect(box.textContent).toContain('SNMP test failed');
    expect(box.querySelector('[data-cause="dns"]')).toBeTruthy();
  });

  it('the error box leaves them to the failed step; the step shows them', async () => {
    await i18n.changeLanguage('en');
    const steps = [
      { step: 'connect', ok: true, detail: '10.0.0.5:443', ms: 3 },
      {
        step: 'tls',
        ok: false,
        detail: 'the certificate is not trusted (add its CA, or pin this certificate)',
        ms: 0,
        cause: 'tls_untrusted',
        hints: [CA],
      },
    ];
    const e = new ApiError(502, 'http_error', 'tls: …', [{ steps } as never], 'tls_untrusted', [
      CA,
    ]);
    render(<ErrorBox error={e} />);
    expect(screen.getByRole('alert').querySelector('[data-testid="net-cause"]')).toBeNull();
    render(<TestSteps steps={steps} />);
    const list = screen.getByTestId('http-test-steps');
    expect(list.querySelectorAll('[data-testid="net-cause"]')).toHaveLength(1);
    expect(list.querySelector('[data-hint="net_tls_ca"]')).toBeTruthy();
  });

  it('a sensor check result', async () => {
    await i18n.changeLanguage('en');
    const r: CheckResult = {
      ok: false,
      status: 'down',
      message: 'Connection to port 22 failed: No route to host',
      duration_ms: 3,
      checked_at: '2026-12-10T10:00:00Z',
      channels: [],
      cause: 'connect',
      hints: [{ code: 'net_connect', text: 'x', values: { host: '10.0.0.9' } }],
    };
    render(<CheckResultView result={r} />);
    expect(screen.getByTestId('net-cause').textContent).toContain(
      'The server could not be reached',
    );
  });

  it('the LDAP test: each failed server names its cause, the hints once', async () => {
    await i18n.changeLanguage('he');
    const hint: NetHint = { code: 'net_refused', text: 'x', values: { host: 'dc1' } };
    const r: LdapTestResult = {
      ok: false,
      discovered_via_dns: false,
      servers: [
        {
          server: 'dc1:389',
          ok: false,
          security: 'starttls',
          latency_ms: null,
          tls: null,
          active_directory: false,
          error: '[Errno 111] Connection refused',
          cause: 'refused',
          hints: [hint],
        },
      ],
      service_bind: { ok: false, error: null },
      base_dn: { ok: false, error: null },
      admin_group: null,
      viewer_group: null,
      message: 'No directory server answered',
      cause: 'refused',
      hints: [hint],
    };
    render(<LdapTestView r={r} />);
    expect(screen.getByTestId('ldap-server-cause').textContent).toBe('החיבור נדחה');
    expect(screen.getAllByTestId('net-cause')).toHaveLength(1);
    await i18n.changeLanguage('en');
  });
});
