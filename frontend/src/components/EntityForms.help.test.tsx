// [help] The group and device forms: every field has its (i) help (SNMP / SSH credentials in each
// mode, dependency, noise protection, alert grouping, ports / ARP, the new device's sensors).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n, { setLanguage } from '../i18n';
import { AuthProvider } from '../hooks/auth';
import { ToastProvider } from './toast';
import { DeviceFormModal, GroupFormModal } from './EntityForms';
import { expectEveryFieldHasHelp, HelpOn } from '../test/help';

const counts = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const dev = (id: number, name: string) => ({
  id,
  name,
  host: `10.0.0.${id}`,
  group_id: 5,
  status: 'up',
  status_counts: counts,
  enabled: true,
});
const TREE = {
  groups: [
    {
      id: 5,
      name: 'Default',
      parent_id: null,
      status: 'up',
      status_counts: counts,
      children: [],
      devices: Array.from({ length: 10 }, (_, i) => dev(i + 1, `sw${i + 1}`)),
    },
  ],
};

beforeEach(async () => {
  setLanguage('en', false);
  await i18n.changeLanguage('en');
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      const json = (status: number, body: unknown) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { 'Content-Type': 'application/json' },
        });
      if (url.startsWith('/api/setup/status')) return json(200, { setup_required: false });
      if (url.startsWith('/api/auth/me'))
        return json(200, {
          user: { id: 1, username: 'admin', role: 'admin', language: 'en', is_active: true },
        });
      if (url.startsWith('/api/settings/public'))
        return json(200, {
          default_language: 'en',
          features: { traps: true, syslog: true, config_backup: true },
        });
      if (url.startsWith('/api/tree')) return json(200, TREE);
      return json(200, { items: [], total: 0, page: 1, page_size: 1000 });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function wrap(ui: React.ReactNode) {
  return render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>
            <HelpOn>{ui}</HelpOn>
          </AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const radio = (kind: string, label: string) =>
  within(screen.getByTestId(`cred-mode-${kind}`)).getByRole('radio', { name: label });

/** the device search box of the dependency picker is a filter of the list, not a setting */
const OPT_OUT = {
  'Parent device: Search…': 'search box that filters the device list of the picker',
};

describe('[help] group and device forms', () => {
  it('device form: manual SNMP v3 authPriv, manual SSH, a parent device', async () => {
    wrap(<DeviceFormModal open onClose={() => undefined} groupId={5} />);
    const dialog = await screen.findByRole('dialog');
    await waitFor(() =>
      expect(within(dialog).getAllByRole('option', { name: 'Default' })).toBeTruthy(),
    );
    fireEvent.click(radio('snmp', 'Manual'));
    fireEvent.change(within(dialog).getByLabelText('Version'), { target: { value: 'v3' } });
    fireEvent.change(within(dialog).getByLabelText('Security level'), {
      target: { value: 'authPriv' },
    });
    fireEvent.click(screen.getByText('SSH credentials (configuration backup)'));
    fireEvent.click(radio('ssh', 'Manual'));
    fireEvent.click(within(dialog).getByLabelText('Depends on device'));
    await screen.findByText('Additional source addresses');
    const r = expectEveryFieldHasHelp(dialog, { optOut: OPT_OUT });
    expect(r.covered).toBe(r.fields - 1);
    expect(r.fields).toBeGreaterThan(40);
  });

  it('device form: v2c community, inherited SSH', async () => {
    wrap(<DeviceFormModal open onClose={() => undefined} groupId={5} />);
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(radio('snmp', 'Manual'));
    const r = expectEveryFieldHasHelp(dialog);
    expect(r.covered).toBe(r.fields);
  });

  it('group form: profile credentials, a parent device', async () => {
    wrap(<GroupFormModal open onClose={() => undefined} />);
    const dialog = await screen.findByRole('dialog');
    fireEvent.click(radio('snmp', 'Profile'));
    fireEvent.click(within(dialog).getByLabelText('Depends on device'));
    const r = expectEveryFieldHasHelp(dialog, { optOut: OPT_OUT });
    expect(r.covered).toBe(r.fields - 1);
  });
});
