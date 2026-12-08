// [infra-F0] View table rendering on real data: status badge, row dot, units and number format
// from the template's declared channel units, "since" as elapsed time; he / en; phone cards.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../../i18n';
import type { ServiceTemplateDetail, ViewPage } from '../../../api/infra';
import { mockFetch } from '../../../test/v13';
import { DashWrap } from '../../../test/dash';
import { mkWidget, ok } from '../../../test/dashFixtures';
import { DashWidgetView } from '../../dash/widgets';
import { displayText, packedVersion, ViewPageRows, viewUnits } from './ViewsTab';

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

describe('[infra-F0] IT-X14 cell status marks', () => {
  const marked = (extra: Partial<ViewPage['rows'][number]> = {}) =>
    viewPage({
      rows: [
        {
          ...viewPage().rows[0],
          cells: { ...viewPage().rows[0].cells, 'channel.free_b': 1024 },
          cell_status: { 'channel.used_pct': 'down', 'channel.free_b': 'up' },
          ...extra,
        },
        { ...viewPage().rows[1], cell_status: {} },
      ],
      columns: [
        ...viewPage().columns,
        { field: 'channel.free_b', title: { en: 'Free', he: 'פנוי' }, address: false },
      ],
    });

  it('down / warning / unknown: colour, glyph and words; up and no key: no mark', async () => {
    routes();
    for (const st of ['down', 'warning', 'unknown'] as const) {
      const { unmount } = render(
        <DashWrap>
          <ViewPageRows p={marked({ cell_status: { 'channel.used_pct': st } })} phone={false} />
        </DashWrap>,
      );
      const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
      const mark = cells[3].querySelector('[data-cell-status]') as HTMLElement;
      expect(mark.getAttribute('data-cell-status')).toBe(st);
      expect(mark.className).toContain(`text-status-${st}`);
      expect(mark.querySelector('svg')).not.toBeNull();
      expect(mark.querySelector('.sr-only')!.textContent).toContain(
        `Used: ${i18n.t(`status.${st}`)}`,
      );
      expect(mark.title).toBe(`Used: ${i18n.t(`status.${st}`)}`);
      // other cells of the row (no key) carry nothing
      expect(cells[4].querySelector('[data-cell-status]')).toBeNull();
      unmount();
    }
    render(
      <DashWrap>
        <ViewPageRows p={marked()} phone={false} />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    // "up" is the normal case: no mark
    expect(within(rows[0]).getAllByRole('cell')[6].querySelector('[data-cell-status]')).toBeNull();
    expect(rows[1].querySelector('[data-cell-status]')).toBeNull();
  });

  it('an older server without cell_status renders as before', () => {
    routes();
    const p = viewPage();
    p.rows.forEach((r) => expect(r).not.toHaveProperty('cell_status'));
    render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    expect(document.querySelector('[data-cell-status]')).toBeNull();
  });

  it('phone card and Hebrew: the mark with the Hebrew column title and status', async () => {
    routes();
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <ViewPageRows p={marked()} phone />
      </DashWrap>,
    );
    const card = screen.getAllByTestId('view-card')[0];
    const mark = card.querySelector('[data-cell-status="down"]') as HTMLElement;
    expect(mark.querySelector('.sr-only')!.textContent).toContain(
      `בשימוש: ${i18n.t('status.down')}`,
    );
    expect(mark.querySelector('svg')).not.toBeNull();
    // the value keeps its LTR island inside the RTL card
    await waitFor(() => expect(mark.querySelector('bdi')!.textContent).toBe('87.5%'));
    expect(mark.querySelector('bdi')!.getAttribute('dir')).toBe('ltr');
  });

  it('dashboard view table widget: the same marks', () => {
    routes();
    const w = mkWidget('t1', 'table', 0, 0, 12, 6);
    render(
      <DashWrap>
        <DashWidgetView
          widget={w}
          result={ok(marked() as never)}
          ctx={{
            canEdit: false,
            variables: [],
            onEdit: vi.fn(),
            onRemove: vi.fn(),
            onRetry: vi.fn(),
          }}
        />
      </DashWrap>,
    );
    expect(
      screen.getByTestId('table-view').querySelector('[data-cell-status="down"]'),
    ).not.toBeNull();
  });
});

describe('[infra-F0] server units (d0cbf51) and rows that no longer exist (3f1b0b2)', () => {
  const withUnits = (extra: Partial<ViewPage> = {}) =>
    viewPage({
      columns: viewPage().columns.map((c) => ({
        ...c,
        unit: c.field === 'channel.used_pct' ? '%' : null,
      })),
      ...extra,
    });

  it('the column unit from the server: no template read, on a kiosk too', () => {
    for (const kiosk of [false, true]) {
      const calls = routes();
      const { unmount } = render(
        <DashWrap>
          <ViewPageRows p={withUnits()} phone={false} kiosk={kiosk} />
        </DashWrap>,
      );
      const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
      expect(cells[3].textContent).toBe('87.5%');
      // unit null → a plain formatted number
      expect(cells[4].textContent).toBe('2,199,023,255.55');
      expect(calls.some((c) => c.url.startsWith('/api/device-templates'))).toBe(false);
      unmount();
      vi.unstubAllGlobals();
    }
  });

  it('a server unit wins over the template; null means no unit', () => {
    routes();
    const p = withUnits();
    p.columns[2] = { ...p.columns[2], unit: null };
    render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    const cells = within(screen.getAllByTestId('view-row')[0]).getAllByRole('cell');
    expect(cells[3].textContent).toBe('87.5');
  });

  it('present: false → "No longer exists" with an icon (table and card); true / absent → nothing', () => {
    routes();
    const p = withUnits();
    p.rows[1] = { ...p.rows[1], present: false };
    p.rows[0] = { ...p.rows[0], present: true };
    const { unmount } = render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    expect(within(rows[0]).queryByTestId('view-row-gone')).toBeNull();
    const gone = within(rows[1]).getByTestId('view-row-gone');
    expect(gone.textContent).toBe('No longer exists');
    expect(gone.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
    // in the first column, next to the instance's name
    expect(within(rows[1]).getAllByRole('cell')[1].textContent).toBe('scratch No longer exists');
    unmount();
    render(
      <DashWrap>
        <ViewPageRows p={p} phone />
      </DashWrap>,
    );
    const cards = screen.getAllByTestId('view-card');
    expect(within(cards[1]).getByTestId('view-row-gone').textContent).toBe('No longer exists');
    expect(within(cards[0]).queryByTestId('view-row-gone')).toBeNull();
  });

  it('Hebrew: "כבר לא קיים"', async () => {
    routes();
    await i18n.changeLanguage('he');
    const p = withUnits();
    p.rows[1] = { ...p.rows[1], present: false };
    render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    expect(screen.getByTestId('view-row-gone').textContent).toBe('כבר לא קיים');
  });
});

describe('ontap-views: why a forecast cell is empty (cell_forecast)', () => {
  const nd = { state: 'not_enough_data', days_of_data: 1, min_days: 3 } as const;
  const page = () => {
    const p = viewPage({
      columns: viewPage().columns.map((c) => ({
        ...c,
        unit: c.field === 'channel.used_pct' ? '%' : null,
      })),
    });
    // row 2 has no value in channel.used_pct: the forecast state says why
    p.rows[1] = { ...p.rows[1], cell_forecast: { 'channel.used_pct': nd } };
    return p;
  };

  it('not_enough_data: muted "Not enough history yet" with the days in the tooltip; no key → "—"', () => {
    routes();
    const p = page();
    p.rows.push({ ...p.rows[1], instance_id: 3, cell_forecast: {} });
    render(
      <DashWrap>
        <ViewPageRows p={p} phone={false} />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    const hint = within(rows[1]).getByTestId('view-forecast-hint');
    expect(hint.textContent).toBe('Not enough history yet');
    expect(hint.getAttribute('title')).toBe('The forecast needs 3 days of history; 1 so far');
    expect(hint.className).toContain('text-ink-subtle');
    expect(within(rows[0]).queryByTestId('view-forecast-hint')).toBeNull(); // a value wins
    expect(within(rows[2]).queryByTestId('view-forecast-hint')).toBeNull();
    expect(within(rows[2]).getAllByRole('cell')[3].textContent).toBe('—');
  });

  it('Hebrew, phone card, other states; an unknown state (newer server) stays "—"', async () => {
    routes();
    await i18n.changeLanguage('he');
    const p = page();
    p.rows.push({
      ...p.rows[1],
      instance_id: 3,
      cell_forecast: { 'channel.used_pct': { ...nd, state: 'not_growing' } },
    });
    p.rows.push({
      ...p.rows[1],
      instance_id: 4,
      cell_forecast: {
        'channel.used_pct': { ...nd, state: 'later' as unknown as typeof nd.state },
      },
    });
    render(
      <DashWrap>
        <ViewPageRows p={p} phone />
      </DashWrap>,
    );
    const cards = screen.getAllByTestId('view-card');
    expect(within(cards[1]).getByTestId('view-forecast-hint').textContent).toBe(
      'אין עדיין מספיק היסטוריה',
    );
    const ng = within(cards[2]).getByTestId('view-forecast-hint');
    expect(ng.textContent).toBe('השימוש אינו גדל');
    expect(ng.getAttribute('title')).toBeNull();
    expect(within(cards[3]).queryByTestId('view-forecast-hint')).toBeNull();
    expect(cards[3].textContent).toContain('—');
  });
});

describe('[cluster-views] a column map / format: enumeration text and packed versions', () => {
  const STATE = {
    '-1': { en: 'Unknown', he: 'לא ידוע' },
    '0': { en: 'Up', he: 'פעיל' },
    '2': { en: 'Paused', he: 'מושהה' },
  };
  const page = (): ViewPage => ({
    ...viewPage(),
    columns: [
      { field: 'label', title: { en: 'Node', he: 'צומת' }, address: false, unit: null },
      {
        field: 'attr.State',
        title: { en: 'State', he: 'מצב' },
        address: false,
        unit: null,
        map: STATE,
      },
      {
        field: 'attr.NodeHighestVersion',
        title: { en: 'Highest version', he: 'הגרסה הגבוהה' },
        address: false,
        unit: null,
        format: 'packed_version',
      },
      { field: 'attr.Votes', title: { en: 'Vote', he: 'קול' }, address: false, unit: null },
    ],
    rows: [0, 2, 7, null].map((st, i) => ({
      instance_id: i + 1,
      device_id: 7,
      cells: {
        label: `N${i + 1}`,
        'attr.State': st,
        'attr.NodeHighestVersion': i === 0 ? 786438 : i === 1 ? '786438' : i === 2 ? -5 : null,
        'attr.Votes': 1234,
      },
      status: null,
      since: null,
    })),
  });

  it('pure: the text of a value, the number of an unknown one, packed versions', () => {
    expect(displayText({ map: STATE }, 0, 'en')).toBe('Up');
    expect(displayText({ map: STATE }, -1, 'he')).toBe('לא ידוע');
    expect(displayText({ map: STATE }, 12345, 'en')).toBe('12345'); // no thousands separator
    expect(displayText({ map: { true: { en: 'Yes', he: 'כן' } } }, true, 'en')).toBe('Yes');
    expect(displayText({}, 0, 'en')).toBeNull();
    expect(displayText({ map: STATE }, null, 'en')).toBeNull();
    expect(packedVersion(786438)).toBe('12.6');
    expect(packedVersion('720907')).toBe('11.11');
    expect(packedVersion(-1)).toBeNull();
    expect(packedVersion('x')).toBeNull();
  });

  it('table (en): mapped text with the raw value kept, version as major.minor, others unchanged', () => {
    render(
      <DashWrap>
        <ViewPageRows p={page()} phone={false} kiosk />
      </DashWrap>,
    );
    const rows = screen.getAllByTestId('view-row');
    const cells = rows.map((r) => within(r).getAllByRole('cell'));
    expect(cells[0][2].textContent).toBe('Up');
    expect(cells[0][2].querySelector('bdi')?.getAttribute('data-raw')).toBe('0');
    expect(cells[0][2].querySelector('bdi')?.getAttribute('title')).toBe('0');
    expect(cells[1][2].textContent).toBe('Paused');
    expect(cells[2][2].textContent).toBe('7'); // not in the map: the number itself
    expect(cells[2][2].querySelector('bdi')?.getAttribute('title')).toBeNull();
    expect(cells[3][2].textContent).toBe('—');
    expect(cells[0][3].textContent).toBe('12.6');
    expect(cells[1][3].textContent).toBe('12.6');
    expect(cells[2][3].textContent).toBe('-5'); // not a packed version: as it is
    expect(cells[3][3].textContent).toBe('—');
    expect(cells[0][4].textContent).toBe('1,234'); // a column without map / format: as before
  });

  it('Hebrew phone cards: the Hebrew text', async () => {
    await i18n.changeLanguage('he');
    render(
      <DashWrap>
        <ViewPageRows p={page()} phone kiosk />
      </DashWrap>,
    );
    const cards = screen.getAllByTestId('view-card');
    expect(cards[0].textContent).toContain('פעיל');
    expect(cards[1].textContent).toContain('מושהה');
    expect(cards[0].textContent).toContain('12.6');
  });
});
