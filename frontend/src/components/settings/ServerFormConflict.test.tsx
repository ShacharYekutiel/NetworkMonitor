// [1.9] Owner decision 8: a settings form never replaces the user's unsaved edits because the
// server copy changed (another admin saved, a live update, a refetch on focus). It shows a notice
// with "Load the change" instead, and a save sends only the fields the user changed.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { useState, type ReactNode } from 'react';
import i18n from '../../i18n';
import { endpoints, qk } from '../../api/endpoints';
import type { AssistantSettings, Settings } from '../../api/types';
import { ToastProvider } from '../toast';
import { mockFetch, type Call } from '../../test/v13';
import { GeneralCard, SmtpCard } from '../../pages/SettingsPage';
import { SensorEventNoiseCard } from './NoiseSettings';
import { ReportSettingsTab } from '../features/Phase3Settings';
import { DataSharingCard } from '../assistant/AssistantSettingsTab';
import { changedFields, sameJson } from '../../hooks/serverForm';

beforeAll(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

const stored: Settings = {
  smtp: {
    host: 'smtp.example.net',
    port: 587,
    security: 'starttls',
    username: null,
    password: null,
    password_set: false,
    from_address: 'netmon@example.net',
    from_name: 'NetMonitor',
  },
  retention_days: 30,
  event_retention_days: 90,
  default_interval_s: 60,
  default_language: 'en',
  public_base_url: null,
  timezone: 'UTC',
  topology_refresh_min: 30,
  port_inventory_min: 10,
  uplink_mac_threshold: 5,
  port_mac_retention_days: 30,
  reverse_dns: true,
  feature_reports_enabled: true,
  report_retention_days: 365,
} as unknown as Settings;

/** The card reads the settings from the query cache, as on the Settings page. */
function mount(card: (s: Settings) => ReactNode) {
  const calls: Call[] = mockFetch((method, url, body) => {
    if (method === 'PUT' && url === '/api/settings') {
      const b = body as Partial<Settings>;
      const cur = qc.getQueryData<Settings>(qk.settings) ?? stored;
      return {
        status: 200,
        body: { ...cur, ...b, smtp: { ...cur.smtp, ...(b.smtp ?? {}) } },
      };
    }
    return { status: 200, body: {} };
  });
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  qc.setQueryData(qk.settings, stored);
  function Live() {
    const q = useQuery({ queryKey: qk.settings, queryFn: endpoints.settings });
    return q.data ? <>{card(q.data)}</> : null;
  }
  render(
    <MemoryRouter>
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <Live />
        </ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
  /** another admin saved (the WebSocket / a refetch put the new copy into the cache) */
  const serverSaves = (patch: Partial<Settings>) =>
    act(async () => {
      const cur = qc.getQueryData<Settings>(qk.settings)!;
      qc.setQueryData(qk.settings, { ...cur, ...patch });
      await new Promise((r) => setTimeout(r, 0)); // the query notifies on the next tick
    });
  const puts = () => calls.filter((c) => c.method === 'PUT');
  return { serverSaves, puts, qc };
}

const notice = () => screen.queryByTestId('server-change-notice');
const input = (form: HTMLElement, label: string) =>
  // the field, not its (i) help button ("Help: <label>")
  within(form).getByLabelText(label, {
    exact: false,
    selector: 'input, select, textarea',
  }) as HTMLInputElement;

describe('[1.9] settings form with separate fields (General)', () => {
  it('keeps the typed value, shows the notice and saves only the changed field', async () => {
    const { serverSaves, puts } = mount((s) => <GeneralCard settings={s} />);
    const form = screen.getByTestId('general-settings');
    fireEvent.change(input(form, 'Measurement retention'), { target: { value: '45' } });
    expect(notice()).toBeNull();
    await serverSaves({ timezone: 'Asia/Jerusalem', default_interval_s: 120 });
    expect(input(form, 'Measurement retention').value).toBe('45');
    expect(notice()).not.toBeNull();
    expect(notice()!.textContent).toContain('Another admin saved a change to these settings.');
    fireEvent.click(within(form).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts().length).toBe(1));
    // the other admin's timezone / interval are not overwritten
    expect(puts()[0].body).toEqual({ retention_days: 45 });
    // after the save the form shows the merged server copy and no notice
    await waitFor(() => expect(notice()).toBeNull());
    expect(input(form, 'Default sensor interval').value).toBe('120');
  });

  it('"Load the change" drops the edits and shows the server values', async () => {
    const { serverSaves } = mount((s) => <GeneralCard settings={s} />);
    const form = screen.getByTestId('general-settings');
    fireEvent.change(input(form, 'Measurement retention'), { target: { value: '45' } });
    await serverSaves({ retention_days: 60 });
    expect(input(form, 'Measurement retention').value).toBe('45');
    fireEvent.click(within(notice()!).getByRole('button', { name: 'Load the change' }));
    expect(input(form, 'Measurement retention').value).toBe('60');
    expect(notice()).toBeNull();
  });

  it('a form without edits follows the server silently', async () => {
    const { serverSaves } = mount((s) => <GeneralCard settings={s} />);
    const form = screen.getByTestId('general-settings');
    await serverSaves({ retention_days: 60 });
    expect(input(form, 'Measurement retention').value).toBe('60');
    expect(notice()).toBeNull();
  });

  it("another card's save (other keys) neither resets the edits nor shows the notice", async () => {
    const { serverSaves } = mount((s) => <GeneralCard settings={s} />);
    const form = screen.getByTestId('general-settings');
    fireEvent.change(input(form, 'Measurement retention'), { target: { value: '45' } });
    await serverSaves({ reverse_dns: false, port_inventory_min: 20 });
    expect(input(form, 'Measurement retention').value).toBe('45');
    expect(notice()).toBeNull();
  });
});

describe('[1.9] settings form with a field-merged object (SMTP)', () => {
  it('sends only the changed smtp field', async () => {
    const { serverSaves, puts } = mount((s) => <SmtpCard settings={s} />);
    const form = screen.getByTestId('smtp-settings');
    fireEvent.change(input(form, 'SMTP server'), { target: { value: 'mail.example.net' } });
    await serverSaves({ smtp: { ...stored.smtp, from_name: 'NOC' } });
    expect(input(form, 'SMTP server').value).toBe('mail.example.net');
    expect(notice()).not.toBeNull();
    fireEvent.click(within(form).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts().length).toBe(1));
    expect(puts()[0].body).toEqual({ smtp: { host: 'mail.example.net' } });
  });
});

describe('[1.9] settings form kept as one object (sensor event noise)', () => {
  it('keeps the typed value, shows the notice, load / save as above', async () => {
    const { serverSaves, puts } = mount((s) => <SensorEventNoiseCard settings={s} />);
    const polls = screen.getByTestId('debounce-polls') as HTMLInputElement;
    fireEvent.change(polls, { target: { value: '3' } });
    await serverSaves({ flap_threshold: 9 } as Partial<Settings>);
    expect(polls.value).toBe('3');
    expect(notice()).not.toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(puts().length).toBe(1));
    expect(puts()[0].body).toEqual({ sensor_event_debounce_polls: 3 });
  });
});

describe('[1.9] generic numeric settings form (Settings → Reports)', () => {
  it('keeps the typed value, shows the notice; load takes the server value', async () => {
    const { serverSaves } = mount((s) => <ReportSettingsTab settings={s} />);
    const days = screen.getByDisplayValue('365') as HTMLInputElement;
    fireEvent.change(days, { target: { value: '400' } });
    await serverSaves({ report_retention_days: 730 } as Partial<Settings>);
    expect(days.value).toBe('400');
    fireEvent.click(within(notice()!).getByRole('button', { name: 'Load the change' }));
    expect(days.value).toBe('730');
  });
});

const assistant = {
  send_config_excerpts: false,
  redact_internal_ips: false,
  internal_cidrs: [],
  chat_redact_ips: true,
} as unknown as AssistantSettings;

describe('[1.9] form seeded from another query (assistant data sharing)', () => {
  it('keeps the edit, shows the notice and saves only the changed field', async () => {
    const calls = mockFetch((method, url, body) =>
      method === 'PUT' && url === '/api/assistant/settings'
        ? { status: 200, body: { ...assistant, ...(body as object) } }
        : undefined,
    );
    let swap: (s: AssistantSettings) => void = () => undefined;
    function Host() {
      const [s, setS] = useState(assistant);
      swap = setS;
      return <DataSharingCard s={s} settings={{} as Settings} />;
    }
    const qc = new QueryClient();
    render(
      <MemoryRouter>
        <QueryClientProvider client={qc}>
          <ToastProvider>
            <Host />
          </ToastProvider>
        </QueryClientProvider>
      </MemoryRouter>,
    );
    const box = screen.getByTestId('assistant-privacy');
    const excerpts = within(box).getByLabelText('Send configuration excerpts') as HTMLInputElement;
    fireEvent.click(excerpts);
    act(() => swap({ ...assistant, chat_redact_ips: false }));
    expect(excerpts.checked).toBe(true);
    expect(notice()).not.toBeNull();
    fireEvent.click(within(box).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ send_config_excerpts: true });
  });
});

describe('[1.9] the notice in Hebrew', () => {
  it('has the Hebrew text and action', () => {
    const he = i18n.getFixedT('he');
    expect(he('serverForm.changed')).toBe('מנהל אחר שמר שינוי בהגדרות האלה.');
    expect(he('serverForm.load')).toBe('טעינת השינוי');
    for (const k of ['serverForm.kept', 'serverForm.loadHint']) expect(he(k)).not.toBe(k);
  });
});

describe('[1.9] changedFields / sameJson', () => {
  it('keeps only the changed top-level keys; a field-merged object only its changed fields', () => {
    const base = { a: 1, b: [1, 2], c: { x: 1, y: 2 }, d: { x: 1, y: 2 } };
    const next = { a: 1, b: [1, 2, 3], c: { x: 1, y: 3 }, d: { x: 5, y: 2 } };
    expect(changedFields(next, base, ['d'])).toEqual({
      b: [1, 2, 3],
      c: { x: 1, y: 3 },
      d: { x: 5 },
    });
    expect(changedFields(base, base)).toEqual({});
    expect(changedFields({ p: 'x' } as { p?: string }, {})).toEqual({ p: 'x' });
  });
  it('compares JSON values structurally', () => {
    expect(sameJson({ a: [1, { b: 2 }] }, { a: [1, { b: 2 }] })).toBe(true);
    expect(sameJson({ a: 1, b: undefined }, { a: 1 })).toBe(true);
    expect(sameJson([1, 2], [2, 1])).toBe(false);
    expect(sameJson({ a: null }, { a: undefined })).toBe(false);
  });
});
