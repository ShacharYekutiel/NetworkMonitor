// [infra-S1] S1-F8 (network lead's condition): the library line's `builtin_count` counts device
// (schema-1) templates only, so with infra ON the service templates carry their own count line next
// to the filter; with infra OFF the page is exactly as today (no line). Fixtures from F0-F2.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import i18n from '../../../i18n';
import { mockFetch } from '../../../test/v13';
import { DashWrap, dashRoutes } from '../../../test/dash';
import { TemplatesPage } from '../../../pages/TemplatesPage';
import real from './__fixtures__/real-templates.json';
import { serviceTemplateCount } from './TemplateFilter';

function routes(o: { areas: boolean; service: number; lang?: 'en' | 'he' }) {
  const base = dashRoutes({ lang: o.lang });
  const services = Array.from({ length: o.service }, (_, i) => ({
    ...real.service,
    id: `${real.service.id}_${i}`,
  }));
  return (m: string, url: string, body: unknown) => {
    if (url.startsWith('/api/settings/public'))
      return {
        status: 200,
        body: { default_language: o.lang ?? 'en', features: { infra_applications: o.areas } },
      };
    if (m === 'GET' && url === '/api/device-templates')
      return {
        status: 200,
        body: { items: [real.device, ...services], library: real.library },
      };
    return base(m, url, body);
  };
}
const show = () =>
  render(
    <DashWrap>
      <TemplatesPage />
    </DashWrap>,
  );

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage('en');
});

describe('[infra-S1] S1-F8 service template count', () => {
  it('counts schema-2 items only', () => {
    expect(serviceTemplateCount([real.device, real.service, real.service])).toBe(2);
    expect(serviceTemplateCount([real.device])).toBe(0);
  });

  it('infra OFF (no service template listed): no count line, the page as today', async () => {
    mockFetch(routes({ areas: false, service: 0 }));
    show();
    await screen.findByText('OPNsense / pfSense firewall');
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByTestId('tpl-service-count')).toBeNull();
    expect(screen.queryByTestId('tpl-filter')).toBeNull();
  });

  it('infra ON with service templates: their own count next to the filter', async () => {
    mockFetch(routes({ areas: true, service: 2 }));
    show();
    expect(await screen.findByTestId('tpl-service-count')).toHaveTextContent('2 service templates');
  });

  it('Hebrew', async () => {
    await i18n.changeLanguage('he');
    mockFetch(routes({ areas: true, service: 1, lang: 'he' }));
    show();
    expect(await screen.findByTestId('tpl-service-count')).toHaveTextContent('תבנית שירות אחת');
  });
});
