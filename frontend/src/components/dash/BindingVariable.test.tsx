// [infra-F0] A binding variable: choose the device; its binding of the template becomes the value.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import i18n from '../../i18n';
import { mockFetch } from '../../test/v13';
import { DashWrap, dashRoutes } from '../../test/dash';
import { VariablesBar } from './VariablesBar';

const tree = {
  groups: [
    {
      id: 1,
      name: 'G',
      parent_id: null,
      sort_order: 0,
      status: 'up',
      status_counts: null,
      children: [],
      devices: [
        { id: 7, name: 'qa-app', host: 'h', status: 'up', sensors: [], sort_order: 0 },
        { id: 8, name: 'sw', host: 'h', status: 'up', sensors: [], sort_order: 0 },
      ],
    },
  ],
};

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] binding variable picker', () => {
  it('older server: device → its binding of the template; a device without one says so', async () => {
    mockFetch(
      dashRoutes({}, (_m, url) => {
        if (url.startsWith('/api/tree')) return { status: 200, body: tree };
        if (url === '/api/devices/7/bindings')
          return {
            status: 200,
            body: {
              items: [
                { id: 31, template_id: 'qa_appliance' },
                { id: 40, template_id: 'other' },
              ],
            },
          };
        if (url === '/api/devices/8/bindings') return { status: 200, body: { items: [] } };
        return undefined;
      }),
    );
    const onChange = vi.fn();
    render(
      <DashWrap>
        <VariablesBar
          variables={[
            {
              key: 'app',
              type: 'binding',
              label: { en: 'Appliance', he: 'מכשיר' },
              default: null,
              filter: { template: 'qa_appliance' },
            },
          ]}
          values={{ app: null }}
          resolved={undefined}
          onChange={onChange}
          phone={false}
        />
      </DashWrap>,
    );
    // a server before IT-X20 (GET /api/bindings → 404): the device-then-binding picker
    await waitFor(() =>
      expect((screen.getByTestId('dash-var-app') as HTMLSelectElement).options.length).toBe(3),
    );
    const sel = screen.getByTestId('dash-var-app') as HTMLSelectElement;
    fireEvent.change(sel, { target: { value: '7' } });
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('app', 31));
    fireEvent.change(sel, { target: { value: '8' } });
    expect(await screen.findByText('This device has no binding of this template.')).toBeTruthy();
  });
});
