// [infra-S1] S1-F6, contract-mocked: the dependency mode "Infrastructure" (hidden while
// infra_virtualization is OFF, sends `mode: "infra"` with null ids), the effective line for an
// `infra` parent, the S1 Protections and Limits rows (only when the server has the keys), and the
// follow maintenance windows (label, no edit, delete that does not re-open) — network screens
// otherwise unchanged; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import i18n from '../../../i18n';
import type { DependencyInput, MaintenanceWindow, Settings } from '../../../api/types';
import { mockFetch, type Call } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { DependencyEditor, dependencyToInput, EffectiveDependencyText } from '../../Dependency';
import { MaintenancePage } from '../../../pages/MaintenancePage';
import { InfraFeatureSection } from '../settings/InfraFeatureSection';
import { isInfraFollowWindow } from './FollowWindow';

function withVirt(on: boolean, lang: 'en' | 'he' = 'en', more?: Parameters<typeof dashRoutes>[1]) {
  const base = dashRoutes({ lang }, more);
  return (m: string, url: string, body: unknown) => {
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_virtualization: on } },
      };
    return base(m, url, body);
  };
}

function Harness({ initial }: { initial: DependencyInput }) {
  const [v, setV] = useState(initial);
  return (
    <>
      <DependencyEditor value={v} onChange={setV} selfDeviceId={60} />
      <output data-testid="dep-out">{JSON.stringify(dependencyToInput(v))}</output>
    </>
  );
}
const NONE: DependencyInput = { mode: 'inherit', device_id: null, sensor_id: null };

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F6 dependency mode', () => {
  it('OFF: the three network modes only', async () => {
    const calls = mockFetch(withVirt(false));
    render(
      <DashWrap>
        <Harness initial={NONE} />
      </DashWrap>,
    );
    await waitFor(() =>
      expect(calls.some((c: Call) => c.url.startsWith('/api/settings/public'))).toBe(true),
    );
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getAllByRole('radio')).toHaveLength(3);
    expect(screen.queryByText(/Infrastructure: each VM follows its current host/)).toBeNull();
  });

  it('ON: "Infrastructure" sends mode infra with null ids, with its hint', async () => {
    mockFetch(withVirt(true));
    render(
      <DashWrap>
        <Harness initial={{ mode: 'device', device_id: 3, sensor_id: 9 }} />
      </DashWrap>,
    );
    const radio = await screen.findByRole('radio', {
      name: 'Infrastructure: each VM follows its current host',
    });
    fireEvent.click(radio);
    expect(JSON.parse(screen.getByTestId('dep-out').textContent!)).toEqual({
      mode: 'infra',
      device_id: null,
      sensor_id: null,
    });
    expect(screen.getByTestId('dep-infra-hint')).toHaveTextContent('after a vMotion the new host');
  });

  it('OFF with a stored infra mode: still shown, with the "off" note', async () => {
    mockFetch(withVirt(false));
    render(
      <DashWrap>
        <Harness initial={{ mode: 'infra', device_id: null, sensor_id: null }} />
      </DashWrap>,
    );
    const radio = await screen.findByRole('radio', { name: /Infrastructure/ });
    expect((radio as HTMLInputElement).checked).toBe(true);
    expect(radio.parentElement).toHaveTextContent('virtualization is off');
  });

  it('effective line for an infra parent; Hebrew', async () => {
    mockFetch(withVirt(true, 'he'));
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <EffectiveDependencyText
          effective={{
            device_id: 41,
            device_name: 'esx1',
            sensor_id: null,
            sensor_name: null,
            source: 'infra',
            group_id: null,
            parent_down: false,
          }}
        />
      </DashWrap>,
    );
    expect(await screen.findByText('(השרת המארח הנוכחי מ-vCenter)')).toBeInTheDocument();
  });
});

describe('[infra-S1] S1-F6 settings rows', () => {
  const show = (s: object) =>
    render(
      <DashWrap>
        <InfraFeatureSection settings={s as Settings} />
      </DashWrap>,
    );

  it('a server without the S1 keys: no S1 rows', () => {
    mockFetch(dashRoutes({}));
    show({ feature_infra_virtualization_enabled: true });
    expect(
      document.querySelector('[data-protection="infra_vsphere_block_excess_privileges"]'),
    ).toBeNull();
    expect(document.querySelector('[data-limit="infra_vsphere_host_device_cap"]')).toBeNull();
  });

  it('another infra area ON, virtualization OFF: the S1 rows stay hidden (S1-F8)', () => {
    mockFetch(dashRoutes({}));
    show({
      feature_infra_servers_enabled: true,
      feature_infra_virtualization_enabled: false,
      infra_maintenance_follows_host: true,
      infra_vsphere_block_excess_privileges: true,
      infra_vsphere_host_device_cap: 200,
    });
    expect(screen.getByTestId('infra-protections')).toBeInTheDocument();
    expect(
      document.querySelector('[data-protection="infra_vsphere_block_excess_privileges"]'),
    ).toBeNull();
    expect(document.querySelector('[data-protection="infra_maintenance_follows_host"]')).toBeNull();
    expect(document.querySelector('[data-limit="infra_vsphere_host_device_cap"]')).toBeNull();
    // F0 rows unchanged
    expect(document.querySelector('[data-protection="infra_auth_backoff_enabled"]')).not.toBeNull();
  });

  it('with the keys: both protections and the Limits rows with reason and range; a switch writes its key', async () => {
    const calls = mockFetch(
      dashRoutes({}, (m, url, body) =>
        m === 'PUT' && url === '/api/settings' ? { status: 200, body: body as object } : undefined,
      ),
    );
    show({
      feature_infra_virtualization_enabled: true,
      infra_maintenance_follows_host: true,
      infra_vsphere_block_excess_privileges: true,
      infra_vsphere_host_device_cap: 200,
      infra_object_picker_max: 50,
      infra_support_end_notice_days: 90,
    });
    const prot = document.querySelector(
      '[data-protection="infra_vsphere_block_excess_privileges"]',
    ) as HTMLElement;
    expect(prot).toHaveTextContent('Block over-privileged vCenter accounts');
    expect(prot).toHaveTextContent('Off: a warning only.');
    expect(
      document.querySelector('[data-protection="infra_maintenance_follows_host"]'),
    ).not.toBeNull();
    const cap = document.querySelector(
      '[data-limit="infra_vsphere_host_device_cap"]',
    ) as HTMLElement;
    expect(cap).toHaveTextContent('A mistaken binding must not create a flood of devices.');
    expect(cap).toHaveTextContent('0–100,000');
    expect(document.querySelector('[data-limit="infra_object_picker_max"]')).not.toBeNull();
    fireEvent.click(within(prot).getByRole('switch'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      infra_vsphere_block_excess_privileges: false,
    });
  });
});

const win = (id: number, extra: Partial<MaintenanceWindow> & Record<string, unknown> = {}) =>
  ({
    id,
    name: `w${id}`,
    enabled: true,
    scope: 'device',
    group_id: null,
    group_name: null,
    device_id: 41,
    device_name: 'esx1',
    kind: 'once',
    starts_at: '2026-12-03T08:00:00Z',
    ends_at: '2026-12-03T20:00:00Z',
    weekdays: null,
    start_time: null,
    duration_min: null,
    timezone: 'UTC',
    comment: '',
    active_now: true,
    occurrence_start: '2026-12-03T08:00:00Z',
    occurrence_end: '2026-12-03T20:00:00Z',
    created_at: '2026-12-03T08:00:00Z',
    updated_at: '2026-12-03T08:00:00Z',
    ...extra,
  }) as unknown as MaintenanceWindow;

describe('[infra-S1] S1-F6 follow maintenance windows', () => {
  function page(lang: 'en' | 'he' = 'en') {
    const calls = mockFetch(
      withVirt(true, lang, (m, url) => {
        if (m === 'GET' && url.startsWith('/api/maintenance-windows'))
          return {
            status: 200,
            body: {
              items: [win(1), win(2, { name: 'esx1 maintenance', infra_follow: 'host' })],
              total: 2,
              page: 1,
              page_size: 1000,
            },
          };
        if (m === 'DELETE' && url === '/api/maintenance-windows/2') return { status: 204 };
        return undefined;
      }),
    );
    render(
      <DashWrap>
        <MaintenancePage />
      </DashWrap>,
    );
    return calls;
  }

  it('label, no edit and no switch for the follow window; delete with the "not re-opened" text', async () => {
    const calls = page();
    const tag = await screen.findByTestId('mw-infra-follow');
    expect(tag).toHaveTextContent('Opened by VMware maintenance follow');
    await screen.findAllByRole('button', { name: 'Edit' });
    const rowOf = (name: string) =>
      screen
        .getAllByText(name)
        .map((x) => x.closest('li'))
        .find((li) => li && within(li).queryByRole('button', { name: 'Delete' }))!;
    const followRow = rowOf('esx1 maintenance');
    const normalRow = rowOf('w1');
    expect(within(normalRow).getByRole('button', { name: 'Edit' })).toBeInTheDocument();
    expect(within(normalRow).getByRole('switch')).toBeInTheDocument();
    expect(within(followRow).queryByRole('button', { name: 'Edit' })).toBeNull();
    expect(within(followRow).queryByRole('switch')).toBeNull();
    // the reason line (network lead): in the row, and in its expanded detail
    expect(within(followRow).getByTestId('mw-infra-follow-reason')).toHaveTextContent(
      'Controlled by VMware maintenance follow; ends when the host leaves maintenance mode.',
    );
    expect(within(normalRow).queryByTestId('mw-infra-follow-reason')).toBeNull();
    fireEvent.click(within(followRow).getByRole('button', { name: 'Upcoming occurrences' }));
    expect(
      await within(followRow).findByTestId('mw-infra-follow-reason-detail'),
    ).toBeInTheDocument();
    fireEvent.click(within(followRow).getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('End this maintenance window early')).toBeInTheDocument();
    expect(
      screen.getByText(/It will not be opened again for this maintenance period of the host/),
    ).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole('button', { name: /Delete|Confirm|OK/ }).at(-1)!);
    await waitFor(() =>
      expect(
        calls.some((c) => c.method === 'DELETE' && c.url === '/api/maintenance-windows/2'),
      ).toBe(true),
    );
    expect(calls.some((c) => c.method === 'PATCH')).toBe(false);
  });

  it('Hebrew label', async () => {
    await i18n.changeLanguage('he');
    page('he');
    expect(await screen.findByTestId('mw-infra-follow')).toHaveTextContent(
      'נפתח על ידי מעקב התחזוקה של VMware',
    );
    expect(screen.getByTestId('mw-infra-follow-reason')).toHaveTextContent(
      'בשליטת מעקב התחזוקה של VMware; מסתיים כשהשרת המארח יוצא ממצב תחזוקה.',
    );
  });

  it('the key is read without widening the type', () => {
    expect(isInfraFollowWindow(win(1))).toBe(false);
    expect(isInfraFollowWindow(win(2, { infra_follow: 'host' }))).toBe(true);
    expect(isInfraFollowWindow(null)).toBe(false);
  });
});
