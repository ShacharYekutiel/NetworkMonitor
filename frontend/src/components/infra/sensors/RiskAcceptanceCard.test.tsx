// [1.11 stage D] the Exchange management-cmdlets risk on the PowerShell collection sensor (api.md
// § [1.11 stage D] "a risk accepted on a sensor"): asked only for that sensor; accepting needs the
// warning dialog's tick and sends {accepted: true, confirm: "accept_risk"}; withdrawing sends
// {accepted: false}; 422 risk_not_applicable is said, nothing changes; viewers see the state only.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { RiskAcceptance } from '../../../api/fewerToggles';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { AuthResolved, waitForAuth } from '../testAuth';
import { RiskAcceptanceCard } from './RiskAcceptanceCard';

const PSRP = { binding_id: null, query: 'collector.status', source: 'psrp' };
const RA = (x: Partial<RiskAcceptance> = {}): RiskAcceptance => ({
  sensor_id: 90,
  risk: 'mgmt_cmdlets',
  applies: true,
  accepted: false,
  origin: null,
  accepted_at: null,
  accepted_by: null,
  ...x,
});

function setup(
  o: { role?: 'admin' | 'viewer'; lang?: 'en' | 'he'; ra?: RiskAcceptance; put?: 'ok' | 'na' } = {},
) {
  let cur = o.ra ?? RA();
  return mockFetch(
    dashRoutes({ role: o.role, lang: o.lang }, (m, url, body) => {
      if (url !== '/api/sensors/90/risk-acceptance') return undefined;
      if (m === 'GET') return { status: 200, body: cur };
      if (m === 'PUT') {
        if (o.put === 'na')
          return {
            status: 422,
            body: { error: { code: 'risk_not_applicable', message: 'no', details: null } },
          };
        const b = body as { accepted: boolean };
        cur = b.accepted
          ? RA({
              accepted: true,
              origin: 'user',
              accepted_by: 'admin',
              accepted_at: '2026-12-27T11:00:00Z',
            })
          : RA();
        return { status: 200, body: cur };
      }
      return undefined;
    }),
  );
}
const show = (config: unknown = PSRP) =>
  render(
    <DashWrap>
      <RiskAcceptanceCard sensor={{ id: 90, device_id: 8, config }} />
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

describe('[1.11 stage D] risk acceptance card', () => {
  it('another sensor: nothing asked, nothing shown', async () => {
    const calls = setup();
    show({ query: 'cpu', source: 'winrm' });
    await waitForAuth();
    expect(screen.queryByTestId('risk-acceptance')).toBeNull();
    expect(calls.some((c) => c.url.includes('risk-acceptance'))).toBe(false);
  });

  it('applies false: nothing shown', async () => {
    setup({ ra: RA({ applies: false }) });
    show();
    await waitForAuth();
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('risk-acceptance')).toBeNull();
  });

  it('accept: the warning, the tick, then PUT with the confirm word', async () => {
    const calls = setup();
    show();
    await waitForAuth('admin');
    expect(await screen.findByTestId('risk-off')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('risk-accept'));
    const dlg = await screen.findByTestId('risk-accept-dialog');
    expect(within(dlg).getByTestId('risk-warning').textContent).toContain('can do more than read');
    const go = within(dlg).getByTestId('risk-accept-do');
    expect(go).toBeDisabled();
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(go);
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      accepted: true,
      confirm: 'accept_risk',
    });
    expect(await screen.findByTestId('risk-accepted')).toHaveTextContent('Accepted by admin');
  });

  it('withdraw: a confirmation, then {accepted: false}', async () => {
    const calls = setup({ ra: RA({ accepted: true, origin: 'upgrade' }) });
    show();
    await waitForAuth('admin');
    expect(await screen.findByTestId('risk-accepted')).toHaveTextContent('Accepted by the upgrade');
    fireEvent.click(screen.getByTestId('risk-withdraw'));
    fireEvent.click(
      within(await screen.findByTestId('risk-withdraw-dialog')).getByTestId('risk-withdraw-do'),
    );
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({ accepted: false });
    expect(await screen.findByTestId('risk-off')).toBeInTheDocument();
  });

  it('422 risk_not_applicable: said in the dialog, nothing changes', async () => {
    setup({ put: 'na' });
    show();
    await waitForAuth('admin');
    fireEvent.click(await screen.findByTestId('risk-accept'));
    const dlg = await screen.findByTestId('risk-accept-dialog');
    fireEvent.click(within(dlg).getByRole('checkbox'));
    fireEvent.click(within(dlg).getByTestId('risk-accept-do'));
    expect(await within(dlg).findByTestId('risk-not-applicable')).toHaveTextContent(
      'does not apply to this sensor',
    );
    expect(within(dlg).getByTestId('risk-accept-do')).toBeDisabled();
  });

  it('a viewer: the state, no buttons (he)', async () => {
    setup({ role: 'viewer', lang: 'he', ra: RA({ accepted: true, origin: 'upgrade' }) });
    show();
    await waitForAuth('viewer');
    expect(await screen.findByTestId('risk-accepted')).toHaveTextContent('התקבל בשדרוג');
    expect(screen.queryByTestId('risk-withdraw')).toBeNull();
    expect(screen.queryByTestId('risk-accept')).toBeNull();
  });
});
