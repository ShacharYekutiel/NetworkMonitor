// [infra-F0] IT-X19: the node saved and its `http_api` credential did not → the form says so, and a
// second Save re-sends only what failed: never a second `POST` of the device or group.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import i18n from '../../../i18n';
import { AuthProvider } from '../../../hooks/auth';
import { ToastProvider } from '../../toast';
import { DeviceFormModal, GroupFormModal } from '../../EntityForms';
import { adminUser, mockFetch } from '../../../test/v13';
import { stubViewport } from '../../../test/dash';
import { withoutCreateOnly } from './nodeSave';

const zero = { up: 0, warning: 0, down: 0, paused: 0, unknown: 0, unreachable: 0, total: 0 };
const newDev = {
  id: 41,
  group_id: 1,
  name: 'nas-9',
  host: '10.0.0.9',
  description: '',
  enabled: true,
  snmp_credentials: null,
  sort_order: 0,
  status: 'unknown',
  status_counts: zero,
  dependency: { mode: 'inherit', device_id: null },
  port_inventory: 'auto',
  arp_collect: 'auto',
};
const newGroup = {
  id: 52,
  parent_id: null,
  name: 'Appliances',
  description: '',
  sort_order: 0,
  dependency: { mode: 'inherit', device_id: null },
  snmp_credentials: null,
  status_counts: zero,
};
const httpProfile = {
  id: 5,
  kind: 'http_api',
  name: 'Appliance API',
  description: '',
  credentials: {},
  usage: { groups: 0, devices: 0, discovery_profiles: 0, devices_effective: 0 },
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
};
const putState = {
  kind: 'http_api',
  mode: 'profile',
  profile_id: 5,
  profile_name: 'Appliance API',
  has_saved_manual: false,
  credentials: null,
  effective: { source: 'self', mode: 'profile', profile_id: 5, profile_name: 'Appliance API' },
};

/** The first credential PUT fails (500), later ones succeed. */
function routes(language = 'en') {
  let puts = 0;
  return (m: string, url: string) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: 'en', features: { infra_applications: true } },
      };
    if (url.startsWith('/api/connection-profiles?') && url.includes('kind=http_api'))
      return { status: 200, body: { items: [httpProfile], total: 1, page: 1, page_size: 1000 } };
    if (url.startsWith('/api/connection-profiles?'))
      return { status: 200, body: { items: [], total: 0, page: 1, page_size: 1000 } };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ ...newGroup, id: 1, name: 'Root', children: [], devices: [] }] },
      };
    if (/\/node-credentials\/http_api$/.test(url) && m === 'PUT') {
      puts += 1;
      if (puts === 1)
        return {
          status: 500,
          body: { error: { code: 'internal_error', message: 'boom', details: null } },
        };
      return { status: 200, body: putState };
    }
    if (url === '/api/devices' && m === 'POST') return { status: 201, body: newDev };
    if (url === '/api/devices/41' && m === 'PATCH') return { status: 200, body: newDev };
    if (url === '/api/groups' && m === 'POST') return { status: 201, body: newGroup };
    if (url === '/api/groups/52' && m === 'PATCH') return { status: 200, body: newGroup };
    return undefined;
  };
}

function wrap(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <MemoryRouter>
          <AuthProvider>{node}</AuthProvider>
        </MemoryRouter>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

async function chooseProfile() {
  const sec = await screen.findByTestId('http-api-section');
  fireEvent.click(
    within(within(sec).getByTestId('http-mode')).getByRole('radio', { name: 'Profile' }),
  );
  const sel = within(sec).getByTestId('http-profile');
  await waitFor(() => expect(within(sel).getAllByRole('option')).toHaveLength(2));
  fireEvent.change(sel, { target: { value: '5' } });
}

const saveBtn = () => screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement;
const count = (calls: { method: string; url: string }[], m: string, url: string) =>
  calls.filter((c) => c.method === m && c.url === url).length;

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-F0] IT-X19 node saved, credential not saved', () => {
  it('new device: POST then PUT 500 → the message; Save again sends only the PUT and closes', async () => {
    const calls = mockFetch(routes());
    const onClose = vi.fn();
    const onCreated = vi.fn();
    wrap(<DeviceFormModal open onClose={onClose} groupId={1} onCreated={onCreated} />);
    const dlg = await screen.findByRole('dialog');
    const inputs = dlg.querySelectorAll('input');
    fireEvent.change(inputs[0], { target: { value: 'nas-9' } });
    fireEvent.change(within(dlg).getByLabelText(/^Host/), { target: { value: '10.0.0.9' } });
    await chooseProfile();
    await waitFor(() => expect(saveBtn().disabled).toBe(false));
    fireEvent.click(saveBtn());
    const alert = await screen.findByText(
      'The device was saved. Its infrastructure credentials (HTTPS API, vSphere) were not saved: Something went wrong on the server.',
    );
    expect(alert.getAttribute('role')).toBe('alert');
    expect(count(calls, 'POST', '/api/devices')).toBe(1);
    expect(onClose).not.toHaveBeenCalled();
    // the typed values stay in the form
    expect((inputs[0] as HTMLInputElement).value).toBe('nas-9');

    fireEvent.click(saveBtn());
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(count(calls, 'POST', '/api/devices')).toBe(1); // never a second device
    expect(count(calls, 'PATCH', '/api/devices/41')).toBe(0); // nothing changed: only the PUT
    expect(count(calls, 'PUT', '/api/devices/41/node-credentials/http_api')).toBe(2);
    expect(calls.filter((c) => c.method === 'PUT').map((c) => c.body)).toEqual([
      { profile_id: 5 },
      { profile_id: 5 },
    ]);
    expect(onCreated).toHaveBeenCalledWith(expect.objectContaining({ id: 41 }));
  });

  it('new device, a field edited after the failure → PATCH of the created device (no auto_sensors), no POST', async () => {
    const calls = mockFetch(routes());
    const onClose = vi.fn();
    wrap(<DeviceFormModal open onClose={onClose} groupId={1} />);
    const dlg = await screen.findByRole('dialog');
    const nameInput = dlg.querySelectorAll('input')[0];
    fireEvent.change(nameInput, { target: { value: 'nas-9' } });
    fireEvent.change(within(dlg).getByLabelText(/^Host/), { target: { value: '10.0.0.9' } });
    await chooseProfile();
    await waitFor(() => expect(saveBtn().disabled).toBe(false));
    fireEvent.click(saveBtn());
    await screen.findByText(/The device was saved\./);
    fireEvent.change(nameInput, { target: { value: 'nas-9b' } });
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(count(calls, 'POST', '/api/devices')).toBe(1);
    const patch = calls.find((c) => c.method === 'PATCH' && c.url === '/api/devices/41')!;
    expect(patch.body).toMatchObject({ name: 'nas-9b', host: '10.0.0.9' });
    expect(patch.body).not.toHaveProperty('auto_sensors');
    const putAt = calls.map((c) => c.method).lastIndexOf('PUT');
    expect(putAt).toBeGreaterThan(calls.indexOf(patch));
  });

  it('new group: the same, with the group wording', async () => {
    const calls = mockFetch(routes());
    const onClose = vi.fn();
    wrap(<GroupFormModal open onClose={onClose} />);
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(dlg.querySelectorAll('input')[0], { target: { value: 'Appliances' } });
    await chooseProfile();
    await waitFor(() => expect(saveBtn().disabled).toBe(false));
    fireEvent.click(saveBtn());
    await screen.findByText(
      'The group was saved. Its infrastructure credentials (HTTPS API, vSphere) were not saved: Something went wrong on the server.',
    );
    fireEvent.click(saveBtn());
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(count(calls, 'POST', '/api/groups')).toBe(1);
    expect(count(calls, 'PATCH', '/api/groups/52')).toBe(0);
    expect(count(calls, 'PUT', '/api/groups/52/node-credentials/http_api')).toBe(2);
  });

  it('Hebrew wording', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes('he'));
    wrap(<GroupFormModal open onClose={() => undefined} />);
    const dlg = await screen.findByRole('dialog');
    fireEvent.change(dlg.querySelectorAll('input')[0], { target: { value: 'Appliances' } });
    const sec = await screen.findByTestId('http-api-section');
    const radios = within(within(sec).getByTestId('http-mode')).getAllByRole('radio');
    fireEvent.click(radios[1]);
    const sel = within(sec).getByTestId('http-profile');
    await waitFor(() => expect(within(sel).getAllByRole('option')).toHaveLength(2));
    fireEvent.change(sel, { target: { value: '5' } });
    const save = dlg.querySelector('button[type="submit"]') as HTMLButtonElement;
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    expect((await screen.findByRole('alert')).textContent).toMatch(
      /^הקבוצה נשמרה\. פרטי ההתחברות שלה לניטור תשתיות \(API ב-HTTPS,‏ vSphere\) לא נשמרו: /,
    );
  });

  it('withoutCreateOnly drops auto_sensors only', () => {
    expect(withoutCreateOnly({ name: 'a', auto_sensors: ['ping'] })).toEqual({ name: 'a' });
  });
});
