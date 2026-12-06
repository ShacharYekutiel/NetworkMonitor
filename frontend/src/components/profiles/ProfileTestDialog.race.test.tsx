// Stale-closure race: a secret typed for one test target is never sent to another one, also when
// "Run test" is clicked right after the target changed (the secret is cleared in an effect).
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { clickWhenReady, RaceProbe, stubFetch } from '../../test/mutationRace';
import { authRoutes, Wrap } from '../../test/v13';
import { ProfileTestDialog } from './ProfileTestDialog';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0 };
const dev = (id: number, name: string) => ({
  id,
  name,
  host: `10.0.0.${id}`,
  status: 'up',
  enabled: true,
  status_counts: counts,
  sensors: [],
});
const TREE = {
  groups: [
    {
      id: 7,
      name: 'Site',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: [dev(11, 'sw-a'), dev(12, 'sw-b')],
    },
  ],
};

describe('profile test: secrets stay with their target', () => {
  it('Run test right after choosing another device sends no secret typed for the previous one', async () => {
    const calls = stubFetch((method, url, body) => {
      if (method === 'GET' && url.startsWith('/api/tree')) return { status: 200, body: TREE };
      if (method === 'GET' && url === '/api/connection-profiles/5')
        return { status: 200, body: { id: 5, kind: 'snmp', name: 'p', credentials: {} } };
      if (method === 'POST' && url === '/api/connection-profiles/5/test') {
        const b = body as { device_id?: number; credentials?: object };
        if (b.device_id === 11 && !b.credentials)
          return {
            status: 422,
            body: {
              error: {
                code: 'secret_required',
                message: 'secret required',
                details: [{ loc: ['body', 'credentials', 'community'], msg: 'required' }],
              },
            },
          };
        return {
          status: 200,
          body: {
            ok: true,
            kind: 'snmp',
            latency_ms: 3,
            sys_name: 'x',
            sys_descr: '',
            sys_object_id: null,
          },
        };
      }
      return authRoutes(method, url);
    });
    render(
      <Wrap auth>
        <RaceProbe>
          <ProfileTestDialog open onClose={() => {}} kind="snmp" name="p" profileId={5} />
        </RaceProbe>
      </Wrap>,
    );
    const dialog = await screen.findByTestId('profile-test-dialog');
    const select = () =>
      within(dialog).getByRole('combobox', { name: 'Device' }) as HTMLSelectElement;
    await waitFor(() => expect(select().options.length).toBeGreaterThan(2));
    fireEvent.change(select(), { target: { value: '11' } });
    const run = () => within(dialog).getByRole('button', { name: i18n.t('profiles.runTest') });
    fireEvent.click(run());
    const secret = await within(dialog).findByTestId('profile-test-secret-community');
    fireEvent.change(secret, { target: { value: 'secret-for-sw-a' } });
    // another device: the typed secret is cleared, and must not go to sw-b
    const clicked = clickWhenReady(
      () => !within(dialog).queryByTestId('profile-test-secrets') && select().value === '12',
      run,
    );
    select().value = '12';
    select().dispatchEvent(new Event('change', { bubbles: true }));
    await clicked;
    await waitFor(() =>
      expect(calls.filter((c) => c.url === '/api/connection-profiles/5/test').length).toBe(2),
    );
    const second = calls.filter((c) => c.url === '/api/connection-profiles/5/test')[1].body as {
      device_id: number;
      credentials?: Record<string, unknown>;
    };
    expect(second.device_id).toBe(12);
    expect(JSON.stringify(second)).not.toContain('secret-for-sw-a');
  });
});
