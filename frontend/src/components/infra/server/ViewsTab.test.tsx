// [infra-F0] View table rendering on real data: status badge, row dot, units and number format
// from the template's declared channel units, "since" as elapsed time; he / en; phone cards.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { ServiceTemplateDetail, ViewPage } from '../../../api/infra';
import { mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { ViewPageRows, viewUnits } from './ViewsTab';

const TEMPLATE = {
  id: 'qa_appliance',
  name: { en: 'QA appliance', he: 'מכשיר בדיקה' },
  sensors: [
    {
      id: 'health',
      name: 'Health',
      query: 'health',
      channels: [
        { key: 'cpu_pct', unit: '%' },
        { key: 'state', unit: '' },
      ],
    },
  ],
  instance_sets: [
    {
      id: 'volumes',
      name: 'Volumes',
      query: 'volumes',
      sensor: {
        channels: [
          { key: 'used_pct', unit: '%' },
          { key: 'free_b', unit: 'B' },
        ],
      },
    },
  ],
  views: [{ id: 'volumes', title: 'Volumes', set: 'volumes' }],
} as ServiceTemplateDetail;

function viewPage(extra: Partial<ViewPage> = {}): ViewPage {
  return {
    binding_id: 1,
    template: 'qa_appliance',
    view: 'volumes',
    title: { en: 'Volumes', he: 'כרכים' },
    columns: [
      { field: 'label', title: { en: 'Volume', he: 'כרך' }, address: false },
      { field: 'status', title: { en: 'Status', he: 'מצב' }, address: false },
      { field: 'channel.used_pct', title: { en: 'Used', he: 'בשימוש' }, address: false },
      { field: 'attr.capacity', title: { en: 'Capacity', he: 'קיבולת' }, address: false },
      { field: 'since', title: { en: 'Since', he: 'מאז' }, address: false },
    ],
    rows: [
      {
        instance_id: 1,
        device_id: 7,
        cells: {
          label: 'data',
          status: 'warning',
          'channel.used_pct': 87.5,
          'attr.capacity': 2199023255.552,
          since: null,
        },
        status: 'warning',
        since: null,
      },
      {
        instance_id: 2,
        device_id: 7,
        cells: {
          label: 'scratch',
          status: null,
          'channel.used_pct': null,
          'attr.capacity': 12,
          since: null,
        },
        status: null,
        since: null,
      },
    ],
    total: 2,
    capped: false,
    next_cursor: null,
    prev_cursor: null,
    ...extra,
  };
}

function routes(template: object | null = TEMPLATE) {
  return mockFetch((_m, url) =>
    url.startsWith('/api/device-templates/qa_appliance')
      ? template
        ? { status: 200, body: template }
        : { status: 404, body: { error: { code: 'not_found', message: 'nf', details: null } } }
      : undefined,
  );
}

beforeEach(async () => {
  await i18n.changeLanguage('en');
});
afterEach(() => vi.unstubAllGlobals());

describe('[infra-F0] view table rendering', () => {
  it('viewUnits: the set sensor first, then template sensors; unknown view → none', () => {
    expect(viewUnits(TEMPLATE, 'volumes')).toEqual({
      'channel.used_pct': '%',
      'channel.free_b': 'B',
      'channel.cpu_pct': '%',
      'channel.state': '',
    });
    expect(viewUnits(undefined, 'volumes')).toEqual({});
  });

  it('status badge (localised, with glyph), filled row dot, unit and number format (en)', async () => {
    routes();
    render(
      <DashWrap>
        <ViewPageRows p={viewPage()} phone={false} />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    const cells = within(rows[0]).getAllByRole('cell');
    // row status dot: a sized element, its word for screen readers
    const dot = cells[0].querySelector('span[aria-hidden="true"]') as HTMLElement;
    expect(dot.className).toContain('inline-block');
    expect(dot.className).toContain('bg-status-warning');
    expect(cells[0].textContent).toBe('Warning');
    // status column: the product's badge, not the raw word
    expect(cells[2].textContent).toBe('Warning');
    expect(cells[2].querySelector('svg')).not.toBeNull();
    // numbers: the declared unit once the template is read; locale grouping otherwise
    await waitFor(() => expect(cells[3].textContent).toBe('87.5%'));
    expect(cells[4].textContent).toBe('2,199,023,255.55');
    // a row without a sensor: no dot, an em dash for empty cells
    const second = within(rows[1]).getAllByRole('cell');
    expect(second[0].textContent).toBe('');
    expect(second[2].textContent).toBe('—');
  });

  it('Hebrew: localised status, digits stay LTR', async () => {
    routes();
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <ViewPageRows p={viewPage()} phone={false} />
      </DashWrap>,
    );
    const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
    expect(cells[2].textContent).toBe(i18n.t('status.warning'));
    expect(cells[2].textContent).not.toBe('warning');
    await waitFor(() => expect(cells[3].textContent).toBe('87.5%'));
    expect(cells[3].querySelector('bdi')?.getAttribute('dir')).toBe('ltr');
  });

  it('template not readable (kiosk / older server): plain formatted numbers, no unit', async () => {
    const calls = routes(null);
    render(
      <DashWrap>
        <ViewPageRows p={viewPage()} phone={false} kiosk />
      </DashWrap>,
    );
    const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
    expect(cells[3].textContent).toBe('87.5');
    // a kiosk never calls the session endpoint
    expect(calls.some((c) => c.url.startsWith('/api/device-templates'))).toBe(false);
  });

  it('"since" as elapsed time, not an ISO string', () => {
    routes();
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-02T12:05:00Z'));
    const p = viewPage();
    p.rows[0].cells.since = '2026-12-02T12:00:00Z';
    render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
    expect(cells[5].textContent).toBe('5:00');
    vi.useRealTimers();
  });

  it('phone cards: dot, badge and unit', async () => {
    routes();
    render(
      <DashWrap>
        <ViewPageRows p={viewPage()} phone />
      </DashWrap>,
    );
    const card = screen.getAllByTestId('view-card')[0];
    expect(card.textContent).toContain('Status');
    await waitFor(() => expect(card.textContent).toContain('87.5%'));
    expect(card.querySelector('.bg-status-warning')).not.toBeNull();
  });
});
