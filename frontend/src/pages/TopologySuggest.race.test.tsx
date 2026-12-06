// Stale-closure race: the suggested parents are preselected in an effect once the suggestions
// arrive. "Apply selected" pressed right away must apply that selection, not the previous one.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import type { DependencySuggestion } from '../api/types';
import { clickWhenReady, RaceProbe, stubFetch } from '../test/mutationRace';
import { Wrap } from '../test/v13';
import { SuggestModal } from './TopologyPage';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const item = (id: number, name: string): DependencySuggestion => ({
  device_id: id,
  device_name: name,
  suggested_parent_id: 1,
  suggested_parent_name: 'core',
  current: { mode: 'inherit', device_id: null, sensor_id: null } as DependencySuggestion['current'],
  effective_parent_id: null,
  hops: 1,
});

describe('topology dependency suggestions', () => {
  it('Apply right after the suggestions appear applies the preselected rows', async () => {
    const calls = stubFetch((method, url) => {
      if (url.startsWith('/api/topology/dependency-suggestions'))
        return {
          status: 200,
          body: { root_device_id: 1, items: [item(2, 'sw-a'), item(3, 'sw-b')] },
          delayMs: 100,
        };
      if (url.startsWith('/api/tree')) return { status: 200, body: { groups: [] } };
      if (method === 'POST' && url === '/api/devices/dependencies')
        return { status: 200, body: { updated: [2, 3] } };
      return undefined;
    });
    render(
      <Wrap>
        <RaceProbe>
          <SuggestModal open onClose={() => {}} />
        </RaceProbe>
      </Wrap>,
    );
    const apply = () =>
      screen.queryByRole('button', { name: i18n.t('topology.applySelected', { count: 2 }) });
    await clickWhenReady(() => (apply() as HTMLButtonElement | null)?.disabled === false, apply);
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const dep = { mode: 'device', device_id: 1, sensor_id: null };
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({
      items: [
        { device_id: 2, dependency: dep },
        { device_id: 3, dependency: dep },
      ],
    });
  });
});
