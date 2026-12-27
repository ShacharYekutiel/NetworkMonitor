// [1.11 stage D] the device page's holds and risk acceptances (api.md § [1.11 stage D]
// `GET /api/devices/{id}/sections`, "Links the upgrade paused"): a held link resumes with
// PATCH /api/bindings/{id} {state: "active"}, a held detached sensor by enabling it; viewers see the
// holds without "Resume"; the accepted risks link to their sensor; he / en.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import type { DeviceSections } from '../../api/fewerToggles';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes } from '../../test/dash';
import { AuthResolved, waitForAuth } from '../infra/testAuth';
import { HoldsBanner, RiskAcceptanceList } from './DeviceSections';

const SECTIONS: DeviceSections = {
  device_id: 8,
  tabs: {
    ports: false,
    logs: false,
    config: false,
    templates: true,
    discovery: false,
    views: false,
    winlogs: false,
  },
  cards: [],
  holds: [
    {
      kind: 'binding',
      id: 31,
      reason: 'area_switch_removed',
      message_l10n: {
        en: 'Paused: the area switch was removed in 1.11. Resume to collect',
        he: 'מושהה: מתג התחום הוסר ב-1.11. יש לחדש כדי לאסוף',
      },
      since: '2026-12-27T10:00:00Z',
    },
    { kind: 'sensor', id: 77, reason: 'area_switch_removed', message_l10n: null, since: null },
  ],
  risk_acceptances: [
    {
      sensor_id: 90,
      sensor_name: 'PowerShell collection',
      risk: 'mgmt_cmdlets',
      applies: true,
      accepted: true,
      origin: 'upgrade',
      accepted_at: '2026-12-27T10:00:00Z',
      accepted_by: null,
    },
  ],
};

function setup(o: { role?: 'admin' | 'viewer'; lang?: 'en' | 'he' } = {}) {
  return mockFetch(
    dashRoutes({ role: o.role, lang: o.lang }, (m, url) => {
      if (m === 'PATCH' && url === '/api/bindings/31')
        return { status: 200, body: { id: 31, state: 'active' } };
      if (m === 'PATCH' && url === '/api/sensors/77')
        return { status: 200, body: { id: 77, enabled: true } };
      return undefined;
    }),
  );
}
const show = (s: DeviceSections = SECTIONS) =>
  render(
    <DashWrap>
      <HoldsBanner
        sections={s}
        deviceId={8}
        nameOf={(h) => (h.kind === 'binding' ? 'Windows Server' : 'Disk C:')}
      />
      <RiskAcceptanceList sections={s} />
      <AuthResolved />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[1.11 stage D] holds and risk acceptances', () => {
  it('nothing without holds or accepted risks', () => {
    setup();
    show({ ...SECTIONS, holds: [], risk_acceptances: [] });
    expect(screen.queryByTestId('device-holds')).toBeNull();
    expect(screen.queryByTestId('device-risks')).toBeNull();
  });

  it('a held link resumes with PATCH {state: active}; a held sensor by enabling it', async () => {
    const calls = setup();
    show();
    await waitForAuth('admin');
    const box = screen.getByTestId('device-holds');
    expect(box.textContent).toContain('2 items were paused by the upgrade');
    const rows = within(box).getAllByTestId('device-hold');
    expect(rows[0].textContent).toContain('Windows Server');
    expect(rows[0].textContent).toContain('the area switch was removed in 1.11');
    expect(rows[1].textContent).toContain('Paused on upgrade: the area switch was removed');
    expect(within(rows[1]).getByRole('link', { name: 'Disk C:' })).toHaveAttribute(
      'href',
      '/sensors/77',
    );
    fireEvent.click(within(rows[0]).getByTestId('hold-resume'));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/bindings/31')).toBe(true));
    expect(calls.find((c) => c.url === '/api/bindings/31')!.body).toEqual({ state: 'active' });
    fireEvent.click(within(rows[1]).getByTestId('hold-resume'));
    await waitFor(() => expect(calls.some((c) => c.url === '/api/sensors/77')).toBe(true));
    expect(calls.find((c) => c.url === '/api/sensors/77')!.body).toEqual({ enabled: true });
  });

  it('a viewer sees the holds, no Resume', async () => {
    setup({ role: 'viewer' });
    show();
    await waitForAuth('viewer');
    expect(screen.getAllByTestId('device-hold')).toHaveLength(2);
    expect(screen.queryByTestId('hold-resume')).toBeNull();
  });

  it('the accepted risk links to its sensor and says who accepted it (he)', async () => {
    setup({ lang: 'he' });
    show();
    await waitFor(() => expect(i18n.language).toBe('he'));
    const r = screen.getByTestId('device-risk');
    expect(within(r).getByRole('link')).toHaveAttribute('href', '/sensors/90');
    expect(r.textContent).toContain('פקודות הניהול של Exchange');
    expect(r.textContent).toContain('התקבל בשדרוג');
    expect(screen.getByTestId('device-holds').textContent).toContain('מושהה: מתג התחום הוסר');
  });
});
