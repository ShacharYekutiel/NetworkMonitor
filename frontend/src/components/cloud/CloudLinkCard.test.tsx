// [1.11 cloud fixes] D: the device page's linked cloud resource; E: the Test steps' en / he detail.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import '../../i18n';
import i18n from '../../i18n';
import { authRoutes, mockFetch, Wrap, type Route } from '../../test/v13';
import { AwsTestSteps } from '../aws/AwsTestSteps';
import { CloudLinkCard } from './CloudLinkCard';

afterEach(() => {
  vi.unstubAllGlobals();
  void i18n.changeLanguage('en');
});

const link = {
  provider: 'aws',
  account_id: '111122223333',
  account_name: 'Prod',
  location: 'eu-west-1',
  type: 'nat_gateway',
  resource_id: 'nat-0abc',
  name: 'egress',
  link: 'created',
  gone: false,
  first_seen: '2026-12-30T10:00:00Z',
  last_seen: '2026-12-31T10:00:00Z',
};

function routes(on: boolean, items: unknown[]): Route {
  return (m, url) => {
    const a = authRoutes(m, url);
    if (a) return a;
    if (m === 'GET' && url === '/api/settings/public')
      return { status: 200, body: { features: { cloud_inventory: on } } };
    if (m === 'GET' && url === '/api/sensor-types') return { status: 200, body: { items: [] } };
    if (m === 'GET' && url === '/api/cloud/device-links/5') return { status: 200, body: { items } };
    return undefined;
  };
}

describe('[1.11 cloud fixes] D: CloudLinkCard', () => {
  it('cloud_inventory ON and a link: provider, type, id, account, region, last seen', async () => {
    mockFetch(routes(true, [link]));
    render(
      <Wrap auth>
        <CloudLinkCard deviceId={5} />
      </Wrap>,
    );
    const card = await screen.findByTestId('device-cloud-link');
    expect(card.textContent).toContain('Cloud resource');
    expect(card.textContent).toContain('egress');
    expect(card.textContent).toContain('AWS · NAT gateway · nat-0abc');
    expect(card.textContent).toContain('Prod 111122223333 · eu-west-1');
    expect(card.textContent).toContain('This device was added for the cloud resource');
    expect(screen.queryByTestId('device-cloud-link-gone')).toBeNull();
  });

  it('a gone resource says it was deleted or not found', async () => {
    mockFetch(routes(true, [{ ...link, gone: true, link: 'joined' }]));
    render(
      <Wrap auth>
        <CloudLinkCard deviceId={5} />
      </Wrap>,
    );
    expect((await screen.findByTestId('device-cloud-link-gone')).textContent).toBe(
      'Deleted or not found in the cloud account',
    );
  });

  it('cloud_inventory OFF: nothing shown and /api/cloud is never requested', async () => {
    const calls = mockFetch(routes(false, [link]));
    render(
      <Wrap auth>
        <CloudLinkCard deviceId={5} />
      </Wrap>,
    );
    await waitFor(() => expect(calls.some((c) => c.url === '/api/settings/public')).toBe(true));
    await new Promise((r) => setTimeout(r, 50));
    expect(screen.queryByTestId('device-cloud-link')).toBeNull();
    expect(calls.some((c) => c.url.startsWith('/api/cloud'))).toBe(false);
  });

  it('ON but no link: nothing shown', async () => {
    const calls = mockFetch(routes(true, []));
    render(
      <Wrap auth>
        <CloudLinkCard deviceId={5} />
      </Wrap>,
    );
    await waitFor(() =>
      expect(calls.some((c) => c.url === '/api/cloud/device-links/5')).toBe(true),
    );
    expect(screen.queryByTestId('device-cloud-link')).toBeNull();
  });

  it('he: translated', async () => {
    mockFetch(routes(true, [link]));
    await i18n.changeLanguage('he');
    render(
      <Wrap>
        <CloudLinkCard deviceId={5} />
      </Wrap>,
    );
    const card = await screen.findByTestId('device-cloud-link');
    expect(card.textContent).toContain('משאב ענן');
    expect(card.textContent).toContain('שער NAT');
  });
});

describe('[1.11 cloud fixes] E: Test step details in the UI language', () => {
  const steps = [
    {
      step: 'regions',
      hop: 0 as const,
      ok: true,
      detail: '2 regions: eu-west-1, us-east-1',
      detail_l10n: {
        en: '2 regions: eu-west-1, us-east-1',
        he: 'אזורים (2): eu-west-1, us-east-1',
      },
      ms: 3,
      error_code: null,
      hints: [],
    },
    {
      step: 'ec2:eu-west-1',
      hop: 0 as const,
      ok: true,
      detail: 'raw only',
      ms: 1,
      error_code: null,
    },
  ];
  it('en shows en, he shows he; a step without detail_l10n shows its detail', async () => {
    const { rerender } = render(
      <Wrap>
        <AwsTestSteps steps={steps} />
      </Wrap>,
    );
    expect(screen.getByText('2 regions: eu-west-1, us-east-1')).toBeTruthy();
    await i18n.changeLanguage('he');
    rerender(
      <Wrap>
        <AwsTestSteps steps={steps} />
      </Wrap>,
    );
    expect(await screen.findByText('אזורים (2): eu-west-1, us-east-1')).toBeTruthy();
    expect(screen.getByText('raw only')).toBeTruthy();
  });
});
