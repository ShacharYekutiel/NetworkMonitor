// Stale-closure race: Apply right after the suggested template was preselected (in an effect, once
// the template list arrives) applies that template, not an empty template id.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import type { Device, DeviceTemplate } from '../api/types';
import { clickWhenReady, RaceProbe, stubFetch, valueOf } from '../test/mutationRace';
import { Wrap } from '../test/v13';
import { ApplyTemplateModal } from './Templates';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const tpl = (id: string, name: string): DeviceTemplate => ({
  id,
  name: { en: name, he: name },
  description: { en: name, he: name },
  requires_snmp: true,
  priority: 1,
  match: [],
  entries: [],
});

const device = {
  id: 7,
  name: 'core-sw',
  effective_snmp_source: 'device',
  identity: { suggested_template: 'hpe_comware' },
} as unknown as Device;

describe('ApplyTemplateModal: Apply straight after the preselection', () => {
  it('applies the preselected template', async () => {
    const calls = stubFetch((method, url) => {
      if (url.startsWith('/api/device-templates'))
        return {
          status: 200,
          body: { items: [tpl('opnsense', 'OPNsense'), tpl('hpe_comware', 'HPE Comware switch')] },
          delayMs: 100,
        };
      if (url.startsWith('/api/devices/7/apply-template/replaces'))
        return { status: 200, body: { items: [] } };
      if (method === 'POST' && url === '/api/devices/7/apply-template')
        return {
          status: 200,
          body: { created: [], skipped: [], failed: [], warnings: [] },
        };
      return undefined;
    });
    render(
      <Wrap>
        <RaceProbe>
          <ApplyTemplateModal open onClose={() => undefined} device={device} />
        </RaceProbe>
      </Wrap>,
    );
    const select = () => screen.queryByRole('combobox', { name: 'Template' });
    const apply = () => screen.queryByRole('button', { name: 'Apply' }) as HTMLButtonElement | null;
    await clickWhenReady(
      () => valueOf(select()) === 'hpe_comware' && apply()?.disabled === false,
      apply,
    );
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    expect(calls.find((c) => c.method === 'POST')!.body).toEqual({ template_id: 'hpe_comware' });
  });
});
