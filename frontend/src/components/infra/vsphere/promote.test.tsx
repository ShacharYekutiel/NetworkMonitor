// [infra-S1] S1-F4, contract-mocked (api.md § [infra-S1] promote, `Device.infra_source`,
// `infra_warnings`, `TreeDevice.infra_warnings`): the Promote dialog's dry-run rendering (templates,
// link suggestions sent in `link`, ambiguous never linked, skipped reasons, cap line), the
// source-object strip with keep / pause / delete for a removed source, the warning mark in the tree
// and the header — and the tree unchanged for network devices; he / en, phone.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { PromoteResult } from '../../../api/infraVsphere';
import type { Device } from '../../../api/types';
import { adminUser, mockFetch, type Call } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { AuthResolved, waitForAuth } from '../testAuth';
import { clickWhenReady } from '../../../test/race';
import { mkVm } from './__fixtures__/vms';
import { InfraWarningIcon, InfraWarningLine } from './InfraWarningMark';
import { defaultLinks, PromoteDialog, promoteBody } from './PromoteDialog';
import { SourceObjectStrip } from './SourceObjectStrip';

const targets = [
  { id: 1, name: 'web01', binding_id: 7, source_name: 'vc1' },
  { id: 2, name: 'web02', binding_id: 7, source_name: 'vc1' },
  { id: 3, name: 'db01', binding_id: 7, source_name: 'vc1' },
  { id: 4, name: 'tpl', binding_id: 7, source_name: 'vc1' },
];
const dry: PromoteResult = {
  created: [
    {
      object_id: 1,
      device_id: null,
      name: 'web01',
      templates: [{ id: 'linux_ssh', ok: false, message: 'no SSH credentials' }],
      match: { device_id: 40, device_name: 'web01-old', by: 'name' },
      ambiguous: false,
    },
    {
      object_id: 2,
      device_id: null,
      name: 'web02',
      templates: [{ id: 'linux_ssh', ok: true, message: null }],
      match: null,
      ambiguous: true,
    },
  ],
  linked: [],
  skipped: [
    { object_id: 3, reason: 'already_device' },
    { object_id: 4, reason: 'vm_template' },
  ],
  count_after: 52,
  cap: 200,
};

type Over = (
  m: string,
  url: string,
  body: unknown,
) => { status: number; body?: unknown } | undefined;
function routes(over?: Over, lang: 'en' | 'he' = 'en') {
  return (m: string, url: string, body: unknown) => {
    const x = over?.(m, url, body);
    if (x) return x;
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: lang } } };
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: lang, features: { infra_virtualization: true } },
      };
    if (url.startsWith('/api/device-templates'))
      return {
        status: 200,
        body: { items: [{ id: 'linux_ssh', name: 'Linux (SSH)', schema: 2 }] },
      };
    if (url.startsWith('/api/tree'))
      return {
        status: 200,
        body: { groups: [{ id: 5, name: 'VMs', children: [], devices: [] }], ungrouped: [] },
      };
    return undefined;
  };
}
const promoteCalls = (calls: Call[]) => calls.filter((c) => c.url === '/api/infra/objects/promote');

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F4 promote body', () => {
  it('unique matches are suggested; ambiguous ones never', () => {
    expect(defaultLinks(dry)).toEqual({ 1: 40 });
    expect(
      promoteBody(
        targets.slice(0, 2),
        { groupId: 5, templates: [], addPing: true },
        { 1: 40 },
        false,
      ),
    ).toEqual({
      object_ids: [1, 2],
      group_id: 5,
      templates: [],
      add_ping: true,
      link: { '1': 40 },
      dry_run: false,
    });
  });
});

describe('[infra-S1] S1-F4 Promote dialog', () => {
  async function open(over: Over) {
    const calls = mockFetch(routes(over));
    const onDone = vi.fn();
    render(
      <DashWrap>
        <PromoteDialog targets={targets} onClose={() => undefined} onDone={onDone} />
      </DashWrap>,
    );
    const dlg = await screen.findByTestId('vm-promote-dialog');
    return { calls, dlg, onDone };
  }

  it('group required; dry run renders templates, suggestions, ambiguous, skipped reasons, cap', async () => {
    const { calls, dlg, onDone } = await open((_m, url, body) =>
      url === '/api/infra/objects/promote'
        ? (body as { dry_run: boolean }).dry_run
          ? { status: 200, body: dry }
          : {
              status: 201,
              body: {
                ...dry,
                created: [dry.created[1]],
                linked: [{ object_id: 1, device_id: 40 }],
              },
            }
        : undefined,
    );
    expect(dlg).toHaveTextContent('Promote 4 virtual machines to devices');
    const preview = within(dlg).getByTestId('vm-promote-preview') as HTMLButtonElement;
    const apply = within(dlg).getByTestId('vm-promote-apply') as HTMLButtonElement;
    expect(preview.disabled).toBe(true);
    await within(within(dlg).getByTestId('vm-promote-group')).findByRole('option', { name: 'VMs' });
    fireEvent.change(within(within(dlg).getByTestId('vm-promote-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    fireEvent.click(await within(dlg).findByRole('checkbox', { name: 'Linux (SSH)' }));
    expect(apply.disabled).toBe(true); // a dry run first
    fireEvent.click(preview);
    await within(dlg).findByTestId('vm-promote-result');
    expect(promoteCalls(calls)[0].body).toEqual({
      object_ids: [1, 2, 3, 4],
      group_id: 5,
      templates: ['linux_ssh'],
      add_ping: true,
      dry_run: true,
    });
    const created = within(dlg).getAllByTestId('vm-promote-created');
    expect(within(created[0]).getByTestId('vm-promote-tpl-fail')).toHaveTextContent(
      'Template linux_ssh: no SSH credentials',
    );
    const link = within(created[0]).getByRole('checkbox', {
      name: 'Link to the existing device web01-old instead (same name)',
    });
    expect((link as HTMLInputElement).checked).toBe(true);
    expect(within(created[1]).getByTestId('vm-promote-ambiguous')).toBeInTheDocument();
    expect(within(created[1]).queryByRole('checkbox')).toBeNull();
    expect(
      within(dlg)
        .getAllByTestId('vm-promote-skipped')
        .map((s) => s.textContent),
    ).toEqual(['db01 — already a device', 'tpl — a vSphere template']);
    expect(within(dlg).getByTestId('vm-promote-cap')).toHaveTextContent(
      'After this, 52 VMs of this vCenter are devices',
    );
    fireEvent.click(apply);
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    expect(promoteCalls(calls)[1].body).toEqual({
      object_ids: [1, 2, 3, 4],
      group_id: 5,
      templates: ['linux_ssh'],
      add_ping: true,
      link: { '1': 40 },
      dry_run: false,
    });
  });

  it('a suggestion turned off is not sent; a change after the dry run asks for a new one', async () => {
    const { calls, dlg } = await open((_m, url) =>
      url === '/api/infra/objects/promote' ? { status: 200, body: dry } : undefined,
    );
    await within(within(dlg).getByTestId('vm-promote-group')).findByRole('option', { name: 'VMs' });
    fireEvent.change(within(within(dlg).getByTestId('vm-promote-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    fireEvent.click(within(dlg).getByTestId('vm-promote-preview'));
    const created = await within(dlg).findAllByTestId('vm-promote-created');
    fireEvent.click(within(created[0]).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('vm-promote-apply'));
    await waitFor(() => expect(promoteCalls(calls)).toHaveLength(2));
    expect((promoteCalls(calls)[1].body as { link?: unknown }).link).toBeUndefined();
    fireEvent.click(within(dlg).getByRole('checkbox', { name: 'Add a ping sensor' }));
    expect(within(dlg).queryByTestId('vm-promote-result')).toBeNull();
    expect((within(dlg).getByTestId('vm-promote-apply') as HTMLButtonElement).disabled).toBe(true);
  });

  // stale-closure regression (see src/test/race.ts): Apply right after the dry run answers
  it('Apply right after the dry run answers sends its suggested links', async () => {
    const { calls, dlg } = await open((_m, url, body) =>
      url === '/api/infra/objects/promote'
        ? (body as { dry_run: boolean }).dry_run
          ? { status: 200, body: dry }
          : {
              status: 201,
              body: { ...dry, created: [], linked: [{ object_id: 1, device_id: 40 }] },
            }
        : undefined,
    );
    await within(within(dlg).getByTestId('vm-promote-group')).findByRole('option', { name: 'VMs' });
    fireEvent.change(within(within(dlg).getByTestId('vm-promote-group')).getByRole('combobox'), {
      target: { value: '5' },
    });
    const apply = () => within(dlg).getByTestId('vm-promote-apply') as HTMLButtonElement;
    const clicked = clickWhenReady(() => !apply().disabled, apply);
    fireEvent.click(within(dlg).getByTestId('vm-promote-preview'));
    await clicked;
    await waitFor(() => expect(promoteCalls(calls)).toHaveLength(2));
    expect((promoteCalls(calls)[1].body as { link?: unknown }).link).toEqual({ '1': 40 });
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes(undefined, 'he'));
    render(
      <DashWrap>
        <PromoteDialog targets={targets.slice(0, 1)} onClose={() => undefined} />
      </DashWrap>,
    );
    const dlg = await screen.findByTestId('vm-promote-dialog');
    expect(dlg).toHaveTextContent('הפיכה להתקן');
    expect(dlg).toHaveTextContent('קבוצה להתקנים');
  });
});

const dev = (extra: Record<string, unknown> = {}) =>
  ({
    id: 60,
    group_id: 5,
    name: 'web01',
    host: '10.0.0.11',
    enabled: true,
    ...extra,
  }) as unknown as Device;
const src = (exists: boolean) => ({
  binding_id: 7,
  source_device_id: 70,
  source_name: 'vc1',
  object_id: 1,
  type: 'vm',
  ref: 'vm-1',
  exists,
  deleted_at: exists ? null : '2026-12-02T10:00:00Z',
});

describe('[infra-S1] S1-F4 source-object strip', () => {
  const objRoute: Over = (_m, url) =>
    url === '/api/infra/objects/1'
      ? {
          status: 200,
          body: mkVm(1, {
            name: 'web01',
            host: { ref: 'host-1', name: 'esx1', device_id: 41 },
            attributes: { power: 'on', tools: 'running', heartbeat: 'green' },
          }),
        }
      : undefined;

  it('existing source: vCenter, power, host, tools; no choice offered', async () => {
    mockFetch(routes(objRoute));
    render(
      <DashWrap>
        <SourceObjectStrip device={dev({ infra_source: src(true) })} />
      </DashWrap>,
    );
    const strip = await screen.findByTestId('source-strip');
    await within(strip).findByText('esx1');
    expect(strip).toHaveTextContent('vc1');
    expect(within(strip).getByTestId('vm-power')).toHaveTextContent('On');
    expect(strip).toHaveTextContent('Tools running');
    expect(within(strip).queryByTestId('source-gone')).toBeNull();
  });

  it('no infra_source (a network device): nothing, no request', async () => {
    const calls = mockFetch(routes());
    const { container } = render(
      <DashWrap>
        <SourceObjectStrip device={dev()} />
      </DashWrap>,
    );
    await new Promise((r) => setTimeout(r, 30));
    expect(container.querySelector('[data-testid="source-strip"]')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/infra/'))).toBe(false);
  });

  it('removed source: keep sends nothing; pause PATCHes enabled false; delete asks first', async () => {
    const calls = mockFetch(
      routes((m, url, body) => {
        if (m === 'PATCH' && url === '/api/devices/60')
          return { status: 200, body: { ...dev(), ...(body as object) } };
        if (m === 'DELETE' && url === '/api/devices/60') return { status: 204 };
        return objRoute(m, url, body);
      }),
    );
    const { unmount } = render(
      <DashWrap>
        <SourceObjectStrip device={dev({ infra_source: src(false) })} />
        <AuthResolved />
      </DashWrap>,
    );
    // source-keep / -pause / -delete are admin controls: they appear once the session is known
    // (../testAuth.tsx); count the requests from then on
    await waitForAuth('admin');
    const gone = await screen.findByTestId('source-gone');
    expect(gone).toHaveTextContent('The source object no longer exists in vCenter (removed');
    const before = calls.length;
    fireEvent.click(within(gone).getByTestId('source-keep'));
    expect(within(gone).getByTestId('source-kept')).toHaveTextContent(
      'The mark stays as information.',
    );
    expect(calls.length).toBe(before);
    // the mark stays
    expect(screen.getByTestId('source-gone')).toBeInTheDocument();
    unmount();

    render(
      <DashWrap>
        <SourceObjectStrip device={dev({ infra_source: src(false) })} />
      </DashWrap>,
    );
    fireEvent.click(await screen.findByTestId('source-pause'));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    expect(calls.find((c) => c.method === 'PATCH')!.body).toEqual({ enabled: false });
    fireEvent.click(screen.getByTestId('source-delete'));
    expect(
      await screen.findByText(
        'Delete device "web01" and all of its sensors? This cannot be undone.',
      ),
    ).toBeInTheDocument();
    expect(calls.some((c) => c.method === 'DELETE')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'DELETE' && c.url === '/api/devices/60')).toBe(true),
    );
  });

  it('Hebrew at phone width', async () => {
    stubViewport(390);
    await i18n.changeLanguage('he');
    mockFetch(routes(objRoute, 'he'));
    render(
      <DashWrap>
        <SourceObjectStrip device={dev({ infra_source: src(false) })} />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth('admin'); // source-keep is an admin control (../testAuth.tsx)
    expect(await screen.findByText('המקור ב-vCenter · מכונה וירטואלית')).toBeInTheDocument();
    expect(screen.getByTestId('source-keep')).toHaveTextContent('השארה');
  });
});

describe('[infra-S1] S1-F4 warning mark', () => {
  it('tree icon and header line only with infra_warnings; nothing for a network device', () => {
    const { container, rerender } = render(
      <>
        <InfraWarningIcon device={{ id: 1, name: 'sw1' }} />
        <InfraWarningLine device={{ id: 1, name: 'sw1' }} />
      </>,
    );
    expect(container.innerHTML).toBe('');
    rerender(
      <>
        <InfraWarningIcon device={{ infra_warnings: ['excess_privileges_accepted'] }} />
        <InfraWarningLine device={{ infra_warnings: ['excess_privileges_accepted', 'bogus'] }} />
      </>,
    );
    expect(screen.getByTestId('tree-infra-warning')).toHaveAttribute(
      'title',
      'Account with more than read rights (risk accepted)',
    );
    const lines = within(screen.getByTestId('device-infra-warnings')).getAllByRole('listitem');
    expect(lines).toHaveLength(1);
    expect(lines[0]).toHaveTextContent('Account with more than read rights (risk accepted)');
    expect(lines[0].querySelector('svg')).not.toBeNull();
  });
});
