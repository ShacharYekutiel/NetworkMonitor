// [1.11 stage D] DEFECT_SP_MEMBERS_LIST: the farm link's set-up lists the farm's confirmed members
// (the preview answer's `members`, each with "Remove from the farm"), never the preview's `items`
// (the servers that are not members yet: offered by "Confirm servers…").
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import i18n from '../../../i18n';
import { adminUser, mockFetch } from '../../../test/v13';
import { DashWrap, stubViewport } from '../../../test/dash';
import { SharePointLinkSetup } from './SharePointLinkSetup';
import { AuthResolved, waitForAuth } from '../testAuth';

const row = (id: number, name: string) => ({
  device_id: id,
  name,
  farm_id: 'f1',
  version: '16.0.17928.20238',
  server_role: 'WebFrontEnd',
  action: 'link',
  source: 'farm_id',
  candidates: [],
});

function setup(members: unknown[], items: unknown[]) {
  return mockFetch((_m, url) => {
    if (url.startsWith('/api/setup/status'))
      return { status: 200, body: { setup_required: false } };
    if (url.startsWith('/api/auth/me'))
      return { status: 200, body: { user: { ...adminUser, language: 'en' } } };
    if (url.startsWith('/api/settings/public'))
      return { status: 200, body: { default_language: 'en', features: {} } };
    if (url.startsWith('/api/infra/sharepoint/7/members/preview'))
      return { status: 200, body: { items, members } };
    return undefined;
  });
}

beforeEach(async () => {
  stubViewport(1280);
  await i18n.changeLanguage('en');
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe('[1.11 stage D] SharePoint link set-up: the farm members', () => {
  it('lists the confirmed members with their role and "Remove", not the candidates', async () => {
    setup(
      [
        { device_id: 11, name: 'sp-app01', server_role: 'Application', version: null },
        { device_id: 12, name: 'sp-wfe01', server_role: 'WebFrontEnd', version: null },
      ],
      [row(13, 'sp-new01')],
    );
    render(
      <DashWrap>
        <SharePointLinkSetup bindingId={7} deviceId={9} name="farm" />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth('admin');
    const ms = await screen.findAllByTestId('sp-member');
    expect(ms).toHaveLength(2);
    expect(within(ms[0]).getByRole('link')).toHaveAttribute('href', '/devices/11');
    expect(ms[0]).toHaveTextContent('sp-app01');
    expect(ms[0]).toHaveTextContent('Application');
    expect(within(ms[1]).getByTestId('sp-remove')).toBeInTheDocument();
    expect(screen.queryByText('sp-new01')).toBeNull();
  });

  it('a farm with candidates only lists no member', async () => {
    setup([], [row(13, 'sp-new01')]);
    render(
      <DashWrap>
        <SharePointLinkSetup bindingId={7} deviceId={9} name="farm" />
        <AuthResolved />
      </DashWrap>,
    );
    await waitForAuth('admin');
    expect(await screen.findByTestId('sp-members-open')).toBeInTheDocument();
    expect(screen.queryByTestId('sp-member')).toBeNull();
    expect(screen.queryByText('sp-new01')).toBeNull();
  });
});
