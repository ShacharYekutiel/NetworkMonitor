// [1.9.0] Owner decision: when the endpoint overrides change, stored credentials must be entered
// again (server: 422 credentials_required_for_endpoint_change). The form makes the secret
// field(s) required with a short explanation and keeps Save / Test disabled until they are
// entered; otherwise it behaves as before.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { Wrap } from '../../test/v13';
import { mkConn, mockAwsFetch } from '../../test/aws';
import { awsFormFrom, awsReentry, overridesChanged } from '../../lib/aws';
import type { AwsConnection } from '../../api/types';
import { AwsConnectionForm } from './AwsConnectionForm';

afterEach(() => {
  vi.unstubAllGlobals();
  void i18n.changeLanguage('en');
});

const STS = { service: 'sts' as const, region: 'us-east-1', url: 'https://vpce-1.sts.example.com' };
const AKID = 'AKIAABCDEFGHIJKLMNOP';

const keys = (extra: Partial<AwsConnection> = {}) =>
  mkConn(1, 'Keys', {
    auth_mode: 'access_key',
    access_key_id: AKID,
    secret_access_key_set: true,
    certificate: null,
    endpoint_overrides: [STS],
    ...extra,
  });

function form(conn: AwsConnection) {
  return render(
    <Wrap>
      <AwsConnectionForm
        connection={conn}
        connections={[conn]}
        assistantOn={false}
        onClose={() => undefined}
        onCreated={() => undefined}
      />
    </Wrap>,
  );
}

const urlInput = (i: number) =>
  screen
    .getByTestId('aws-overrides')
    .querySelector(`[data-override="${i}"]`)!
    .querySelectorAll('input')[1];
const save = () => screen.getByTestId('aws-save') as HTMLButtonElement;
const test = () => screen.getByTestId('aws-test') as HTMLButtonElement;

describe('[1.9.0] endpoint change → stored credentials entered again (pure)', () => {
  it('overridesChanged: added / changed only; removal, order, case and slash are no change', () => {
    const ra = { service: 'rolesanywhere' as const, region: 'us-east-1', url: 'https://ra.x' };
    expect(overridesChanged([STS], [STS, ra])).toBe(true);
    expect(overridesChanged([STS], [{ ...STS, url: 'https://evil.example.net' }])).toBe(true);
    expect(overridesChanged([STS, ra], [STS])).toBe(false);
    expect(overridesChanged([STS, ra], [])).toBe(false);
    expect(overridesChanged([STS, ra], [{ ...ra, url: 'HTTPS://RA.X/' }, STS])).toBe(false);
  });

  it('awsReentry per mode, entered / cleared values and the mode switch', () => {
    const evil = [{ ...STS, url: 'https://evil.example.net' }];
    const c = keys({ session_token_set: true });
    const f = { ...awsFormFrom(c), overrides: evil };
    expect(awsReentry(f, c)).toEqual(['secret_access_key', 'session_token']);
    expect(awsReentry({ ...f, secret_access_key: 's', clear_session_token: true }, c)).toEqual([]);
    expect(awsReentry({ ...awsFormFrom(c), overrides: [] }, c)).toEqual([]); // removal only
    expect(awsReentry(awsFormFrom(c), c)).toEqual([]); // unchanged
    expect(awsReentry({ ...f, auth_mode: 'default_chain' }, c)).toEqual([]); // nothing stored used
    // Roles Anywhere: the stored certificate key / a pending CSR key
    const ra = mkConn(2, 'RA', { endpoint_overrides: [STS] });
    expect(awsReentry({ ...awsFormFrom(ra), overrides: evil }, ra)).toEqual(['certificate']);
    expect(
      awsReentry({ ...awsFormFrom(ra), overrides: evil }, { ...ra, certificate_host_files: true }),
    ).toEqual([]);
    // switching back to the mode that uses the stored secret while overrides exist
    const chain = keys({ auth_mode: 'default_chain' });
    expect(awsReentry({ ...awsFormFrom(chain), auth_mode: 'access_key' }, chain)).toEqual([
      'secret_access_key',
    ]);
    expect(
      awsReentry({ ...awsFormFrom(chain), auth_mode: 'access_key', overrides: [] }, chain),
    ).toEqual([]);
    expect(awsReentry(awsFormFrom(c), null)).toEqual([]); // a new connection carries its own
  });
});

describe('[1.9.0] AwsConnectionForm: secret required after an endpoint change', () => {
  it('a changed override URL makes the secret required; Save sends it again', async () => {
    const calls = mockAwsFetch((m) =>
      m === 'PATCH' ? { status: 200, body: keys() } : { status: 200, body: [] },
    );
    form(keys());
    const secret = screen.getByTestId('aws-secret_access_key') as HTMLInputElement;
    expect(secret.getAttribute('aria-required')).toBeNull();
    expect(document.querySelector('[data-reentry]')).toBeNull();
    fireEvent.change(urlInput(0), { target: { value: 'https://evil.example.net' } });
    expect(secret.getAttribute('aria-required')).toBe('true');
    expect(screen.getByText(/enter the secret access key again to save or test/)).toBeTruthy();
    expect(save().disabled).toBe(true);
    expect(test().disabled).toBe(true);
    fireEvent.change(secret, { target: { value: 'wJalrXUtnFEMI/K7MDENG' } });
    expect(document.querySelector('[data-reentry]')).toBeNull();
    expect(save().disabled).toBe(false);
    expect(test().disabled).toBe(false);
    fireEvent.click(save());
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toMatchObject({
      endpoint_overrides: [{ ...STS, url: 'https://evil.example.net' }],
      secret_access_key: 'wJalrXUtnFEMI/K7MDENG',
    });
  });

  it('an added override makes the stored session token required too (or cleared)', () => {
    mockAwsFetch(() => ({ status: 200, body: [] }));
    form(keys({ session_token_set: true }));
    fireEvent.click(screen.getByTestId('add-override'));
    const row = screen.getByTestId('aws-overrides').querySelector('[data-override="1"]')!;
    fireEvent.change(row.querySelectorAll('input')[0], { target: { value: 'eu-west-1' } });
    fireEvent.change(urlInput(1), { target: { value: 'https://evil.example.net' } });
    const token = screen.getByTestId('aws-session_token');
    expect(token.getAttribute('aria-required')).toBe('true');
    expect(screen.getByText(/paste the session token again/)).toBeTruthy();
    fireEvent.change(screen.getByTestId('aws-secret_access_key'), { target: { value: 's3cr3t' } });
    expect(save().disabled).toBe(true); // the token is still missing
    fireEvent.click(screen.getByLabelText('Clear the stored session token'));
    expect(save().disabled).toBe(false);
  });

  it('removing an override only (back to AWS) needs nothing; the form behaves as before', () => {
    mockAwsFetch(() => ({ status: 200, body: [] }));
    form(keys());
    fireEvent.click(screen.getByLabelText('Remove'));
    expect(document.querySelector('[data-reentry]')).toBeNull();
    expect(screen.getByTestId('aws-secret_access_key').getAttribute('aria-required')).toBeNull();
    expect(save().disabled).toBe(false);
    expect(test().disabled).toBe(false);
  });

  it('a Roles Anywhere connection explains how to enter the certificate again', () => {
    mockAwsFetch(() => ({ status: 200, body: [] }));
    form(mkConn(2, 'RA', { endpoint_overrides: [STS] }));
    expect(screen.queryByTestId('aws-reentry-certificate')).toBeNull();
    fireEvent.change(urlInput(0), { target: { value: 'https://evil.example.net' } });
    expect(screen.getByTestId('aws-reentry-certificate').textContent).toMatch(
      /Delete the certificate, save the endpoint change, then upload/,
    );
    expect(save().disabled).toBe(true);
  });

  it('Hebrew text', async () => {
    mockAwsFetch(() => ({ status: 200, body: [] }));
    await i18n.changeLanguage('he');
    form(keys());
    fireEvent.change(urlInput(0), { target: { value: 'https://evil.example.net' } });
    expect(screen.getByText(/הזן שוב את מפתח הגישה הסודי/)).toBeTruthy();
  });
});
