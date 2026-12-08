// Stale-closure race: Save right after the stored home-map settings appear never saves the
// defaults the form started with. [1.9] Only the changed keys are sent: none here.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { clickWhenReady, RaceProbe, stubFetch } from '../../test/mutationRace';
import { Wrap } from '../../test/v13';
import { MapEditSheet } from './MapEditSheet';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const stored = { mode: 'auto', show_internet: false, backbone_device_ids: [], max_groups: 6 };

describe('home map sheet', () => {
  it('Save straight after load keeps the stored settings (sends no default values)', async () => {
    const calls = stubFetch((method, url, body) => {
      if (url === '/api/settings/home-map')
        return method === 'PUT'
          ? { status: 200, body }
          : { status: 200, body: stored, delayMs: 100 };
      if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
      return undefined;
    });
    render(
      <Wrap>
        <RaceProbe>
          <MapEditSheet open onClose={() => {}} />
        </RaceProbe>
      </Wrap>,
    );
    const internet = () => screen.queryByRole('switch', { name: i18n.t('home.map.showInternet') });
    const save = () => screen.queryByRole('button', { name: i18n.t('common.save') });
    await clickWhenReady(() => internet()?.getAttribute('aria-checked') === 'false', save);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({});
  });
});
