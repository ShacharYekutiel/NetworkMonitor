// Owner defect (release-infra bef8545): while an infra area is ON, GET /api/device-templates also lists
// the schema-2 service templates (api.md [infra-F0]: exactly `ServiceTemplateListItem`, no `entries`,
// `match` or `priority`). The network "Apply template" dialog offered them, and choosing one — the owner hit
// "VMware vCenter Server" on a vSphere service device and "אשכול NetApp ONTAP" on a storage device —
// blanked the page: "TypeError: Cannot read properties of undefined (reading 'some')" in
// hasInterfacesEntry (lib/templates.ts) from ApplyTemplateModal. A service template is bound (device ›
// Templates › bind), never applied, so the apply list is the schema-1 templates only.
// The fixture is the real list of schema-2 items of a fresh server with every infra area ON (S1–S7).
import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../i18n';
import type { Device, DeviceTemplate } from '../api/types';
import { hasInterfacesEntry } from '../lib/templates';
import { ApplyTemplateModal } from './Templates';
import { mockFetch, Wrap } from '../test/v13';
import services from './__fixtures__/serviceTemplateListItems.json';

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

const device = (kind: string) =>
  ({
    id: 7,
    name: `qa-${kind}`,
    infra_kind: kind,
    effective_snmp_source: 'device',
  }) as unknown as Device;

const plain: DeviceTemplate = {
  id: 'generic_linux',
  name: { en: 'Generic Linux', he: 'Generic Linux' },
  description: { en: 'Linux host', he: 'מארח Linux' },
  requires_snmp: true,
  priority: 1,
  match: [],
  entries: [],
};

function routes() {
  return mockFetch((method, url) => {
    if (url.startsWith('/api/device-templates'))
      return { status: 200, body: { items: [plain, ...services] } };
    if (method === 'GET' && url.startsWith('/api/devices/7/apply-template/'))
      return { status: 200, body: { items: [], inventory: 'ok' } };
    return undefined;
  });
}

const CASES: [string, string][] = services.map((s) => [s.id, s.name.en]);

describe('apply template with schema-2 service templates in the list', () => {
  it('the fixture covers ONTAP and vSphere, and no service item has entries (contract)', () => {
    expect(CASES.map((c) => c[0])).toEqual(
      expect.arrayContaining(['netapp_ontap', 'vmware_vcenter', 'vmware_esxi_host']),
    );
    for (const s of services) {
      expect('entries' in s, s.id).toBe(false);
      expect(hasInterfacesEntry(s as unknown as DeviceTemplate), s.id).toBe(false);
    }
  });

  describe.each(['en', 'he'] as const)('%s', (lang) => {
    it.each(CASES)(
      '%s (%s): not offered; choosing it anyway keeps the dialog rendered',
      async (id) => {
        await i18n.changeLanguage(lang);
        routes();
        render(
          <Wrap>
            <ApplyTemplateModal
              open
              onClose={() => {}}
              device={device(id === 'netapp_ontap' ? 'storage' : 'service')}
            />
          </Wrap>,
        );
        const select = (await screen.findByRole('combobox')) as HTMLSelectElement;
        await waitFor(() =>
          expect([...select.options].map((o) => o.value)).toContain('generic_linux'),
        );
        expect([...select.options].map((o) => o.value)).not.toContain(id);
        // a one-line hint sends service templates to the device's bind section
        expect((await screen.findByTestId('apply-service-hint')).textContent).toContain(
          lang === 'he' ? '„קישור תבנית”' : '“Link a template”',
        );
        // what the owner did (forced, as the old option list allowed)
        fireEvent.change(select, { target: { value: id } });
        fireEvent.change(select, { target: { value: 'generic_linux' } });
        expect(await screen.findByText(lang === 'he' ? 'מארח Linux' : 'Linux host')).toBeTruthy();
      },
    );
  });
});
