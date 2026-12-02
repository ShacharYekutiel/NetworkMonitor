// [dash-D1] D1-F7: the editor in the DOM — pointer drag and resize (desktop LTR / RTL, phone),
// keyboard with announcements and focus, the widget menu, saving with If-Match.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import i18n from '../../i18n';
import { DashWrap, dashRoutes, mockFetchHeaders, stubViewport, type HCall } from '../../test/dash';
import {
  mkDashboard,
  mkData,
  mkDefinition,
  mkWidget,
  ok,
  valuePayload,
} from '../../test/dashFixtures';
import type { Dashboard, DashboardDefinition } from '../../api/dashboards';
import { Link } from 'react-router';
import { DashRoutes } from './DashRoutes';

// geometry of the stubbed layout: grid at (100, 50), 944 px wide → 64 px columns, 80 px stride;
// 48 px rows, 64 px stride
const G = { left: 100, top: 50, width: 944 };
const STRIDE = 80;
const ROW = 64;

/** getBoundingClientRect from the cells' grid placement (jsdom has no layout). */
function stubLayout() {
  const orig = Element.prototype.getBoundingClientRect;
  Element.prototype.getBoundingClientRect = function (this: Element) {
    const el = this as HTMLElement;
    const rtl = document.documentElement.dir === 'rtl';
    const rect = (left: number, top: number, width: number, height: number) =>
      ({
        left,
        top,
        width,
        height,
        right: left + width,
        bottom: top + height,
        x: left,
        y: top,
      }) as DOMRect;
    if (el.dataset?.testid === 'dash-grid') return rect(G.left, G.top, G.width, 2000);
    if (el.dataset?.cell) {
      const grid = el.parentElement!;
      if (grid.dataset.layout === 'edit-phone') {
        const cells = [...grid.children] as HTMLElement[];
        cells.sort((a, b) => Number(a.style.order) - Number(b.style.order));
        let top = G.top;
        for (const c of cells) {
          const h = parseFloat(c.style.height);
          if (c === el) return rect(G.left, top, G.width, h);
          top += h + 16;
        }
      }
      const [c, w] = el.style.gridColumn.split(' / span ').map(Number);
      const [r, h] = el.style.gridRow.split(' / span ').map(Number);
      const width = w * STRIDE - 16;
      const left = rtl ? G.left + G.width - (c - 1) * STRIDE - width : G.left + (c - 1) * STRIDE;
      return rect(left, G.top + (r - 1) * ROW, width, h * ROW - 16);
    }
    return orig.call(this);
  };
  return () => {
    Element.prototype.getBoundingClientRect = orig;
  };
}

const DEF: DashboardDefinition = mkDefinition([
  mkWidget('a', 'value', 0, 0, 3, 2),
  mkWidget('b', 'value', 3, 0, 3, 2),
  mkWidget('c', 'text', 0, 2, 12, 2, { options: { markdown: 'Notes' } }),
]);

function setup(
  o: {
    dash?: Dashboard;
    lang?: 'en' | 'he';
    put?: (b: unknown) => { status: number; body?: unknown };
  } = {},
) {
  const dash = o.dash ?? mkDashboard(5, DEF);
  return mockFetchHeaders(
    dashRoutes({ dashboards: true, lang: o.lang }, (m, url, body) => {
      if (m === 'GET' && url === '/api/dashboards/5') return { status: 200, body: dash };
      if (m === 'POST' && url === '/api/dashboards/5/data')
        return {
          status: 200,
          body: mkData({ a: ok(valuePayload()), b: ok(valuePayload()), c: ok(null) }),
        };
      if (m === 'PUT' && url === '/api/dashboards/5')
        return (
          o.put?.(body) ?? {
            status: 200,
            body: { ...dash, ...(body as object), revision: dash.revision + 1 },
          }
        );
      return undefined;
    }),
  );
}

const editor = () =>
  render(
    <DashWrap path="/dashboards/5/edit" pattern="/dashboards/*">
      <DashRoutes />
    </DashWrap>,
  );
const cell = (id: string) => document.querySelector(`[data-cell="${id}"]`) as HTMLElement;
const handle = (id: string) => within(cell(id)).getByTestId('drag-handle');
const resizer = (id: string) => within(cell(id)).getByTestId('resize-handle');
const place = (id: string) => [cell(id).style.gridColumn, cell(id).style.gridRow];

async function saveAndGetBody(calls: HCall[]) {
  fireEvent.click(screen.getByTestId('dash-done'));
  await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
  return calls.find((c) => c.method === 'PUT')!;
}

let restore: () => void;
beforeEach(async () => {
  await i18n.changeLanguage('en');
  restore = stubLayout();
});
afterEach(() => {
  restore();
  vi.unstubAllGlobals();
  document.documentElement.dir = 'ltr';
});

const drag = (
  el: HTMLElement,
  from: [number, number],
  to: [number, number][],
  end: 'up' | 'cancel' = 'up',
) => {
  fireEvent.pointerDown(el, {
    pointerId: 1,
    button: 0,
    pointerType: 'mouse',
    clientX: from[0],
    clientY: from[1],
  });
  for (const [x, y] of to)
    fireEvent.pointerMove(document, { pointerId: 1, clientX: x, clientY: y });
  if (end === 'up')
    fireEvent.pointerUp(document, { pointerId: 1, clientX: to.at(-1)![0], clientY: to.at(-1)![1] });
  else fireEvent.pointerCancel(document, { pointerId: 1 });
};

describe('[dash-D1] editor: pointer (desktop)', () => {
  it('drags a widget to another cell; the ghost follows; Done saves x / y with If-Match', async () => {
    const calls = setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    expect(place('a')).toEqual(['1 / span 3', '1 / span 2']);
    // grab "a" by its handle (10 px inside) and move to column 7 (x = 6), row 1
    fireEvent.pointerDown(handle('a'), {
      pointerId: 1,
      button: 0,
      pointerType: 'mouse',
      clientX: 110,
      clientY: 60,
    });
    expect(screen.getByTestId('drag-ghost')).toBeInTheDocument();
    fireEvent.pointerMove(document, { pointerId: 1, clientX: 100 + 6 * STRIDE + 10, clientY: 60 });
    expect(place('a')).toEqual(['7 / span 3', '1 / span 2']);
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('dragging');
    fireEvent.pointerUp(document, { pointerId: 1 });
    expect(screen.queryByTestId('drag-ghost')).toBeNull();
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('editing');
    const put = await saveAndGetBody(calls);
    expect(put.headers['If-Match']).toBe('"3"');
    const ws = (put.body as { definition: DashboardDefinition }).definition.widgets;
    expect(ws.find((w) => w.id === 'a')).toMatchObject({ x: 6, y: 0, w: 3, h: 2 });
    expect((put.body as { definition: DashboardDefinition }).definition.mobile).toEqual(DEF.mobile);
  });

  it('dropping onto another widget pushes it down; pointercancel and Escape restore', async () => {
    setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    drag(handle('c'), [110, 50 + 2 * ROW + 10], [[110, 60]]);
    expect(place('c')).toEqual(['1 / span 12', '1 / span 2']);
    expect(place('a')).toEqual(['1 / span 3', '3 / span 2']);
    drag(
      handle('b'),
      [100 + 3 * STRIDE + 10, 50 + 2 * ROW + 10],
      [[100 + 9 * STRIDE + 10, 50 + 2 * ROW + 10]],
      'cancel',
    );
    expect(place('b')).toEqual(['4 / span 3', '3 / span 2']);
    fireEvent.pointerDown(handle('b'), {
      pointerId: 2,
      button: 0,
      pointerType: 'touch',
      clientX: 100 + 3 * STRIDE + 10,
      clientY: 50 + 2 * ROW + 10,
    });
    fireEvent.pointerMove(document, {
      pointerId: 2,
      clientX: 100 + 9 * STRIDE + 10,
      clientY: 50 + 2 * ROW + 10,
    });
    expect(place('b')).toEqual(['10 / span 3', '3 / span 2']);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(place('b')).toEqual(['4 / span 3', '3 / span 2']);
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('editing');
  });

  it('resizes from the end corner (wider and taller), pushing the widget below', async () => {
    setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    // the corner of "b" is at x = 100 + 6·80 − 16, y = 50 + 2·64 − 16; drag 2 columns and 1 row further
    drag(resizer('b'), [564, 162], [[564 + 2 * STRIDE, 162 + ROW]]);
    expect(place('b')).toEqual(['4 / span 5', '1 / span 3']);
    expect(place('c')).toEqual(['1 / span 12', '4 / span 2']);
  });

  it('only the handles take the pointer: touch-action none and 44 px targets on the handles only', async () => {
    setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    for (const el of [handle('a'), resizer('a')]) {
      expect(el.className).toContain('touch-none');
      expect(el.className).toMatch(/h-11/);
    }
    expect(cell('a').className).not.toContain('touch-none');
    expect(handle('a').tagName).toBe('BUTTON');
    expect(handle('a').getAttribute('aria-roledescription')).toBe('draggable widget');
  });
});

describe('[dash-D1] editor: pointer in Hebrew (RTL)', () => {
  it('a widget at x = 0 sits at the right; dragging to the left increases its logical x', async () => {
    await i18n.changeLanguage('he');
    document.documentElement.dir = 'rtl';
    const calls = setup({ lang: 'he' });
    editor();
    await screen.findAllByTestId('edit-frame');
    await waitFor(() => expect(document.documentElement.dir).toBe('rtl'));
    const right = G.left + G.width;
    expect(cell('a').getBoundingClientRect().right).toBe(right);
    // grab 10 px inside its right edge, move 2 columns to the left on screen
    drag(handle('a'), [right - 10, 60], [[right - 10 - 2 * STRIDE, 60]]);
    expect(place('a')).toEqual(['3 / span 3', '1 / span 2']);
    const put = await saveAndGetBody(calls);
    expect(
      (put.body as { definition: DashboardDefinition }).definition.widgets.find(
        (w) => w.id === 'a',
      ),
    ).toMatchObject({ x: 2 });
  });
});

describe('[dash-D1] editor: phone', () => {
  it('the top handle moves in the order, the bottom handle sets the height; only `mobile` changes', async () => {
    stubViewport(390);
    const calls = setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    expect(screen.getByTestId('dash-grid').getAttribute('data-layout')).toBe('edit-phone');
    // phone cells: a (0..112), b (128..240), c (256..368) from top 50; drag "a" below "b"
    const aTop = cell('a').getBoundingClientRect().top;
    drag(handle('a'), [200, aTop + 10], [[200, 50 + 128 + 112 / 2 + 20]]);
    expect(cell('a').style.order).toBe('1');
    expect(cell('b').style.order).toBe('0');
    // the bottom edge of "c": make it 4 rows high
    const c = cell('c').getBoundingClientRect();
    drag(resizer('c'), [200, c.bottom - 5], [[200, c.top + 4 * ROW - 16]]);
    expect(cell('c').style.height).toBe(`${4 * 48 + 3 * 16}px`);
    // no width presets on a phone
    fireEvent.click(within(cell('a')).getByRole('button', { name: /Widget menu/ }));
    expect(within(screen.getByTestId('widget-menu')).queryByText('Full width')).toBeNull();
    const put = await saveAndGetBody(calls);
    const def = (put.body as { definition: DashboardDefinition }).definition;
    expect(def.mobile).toEqual({ order: ['b', 'a', 'c'], heights: { c: 4 } });
    expect(def.widgets).toEqual(DEF.widgets);
  });
});

describe('[dash-D1] editor: keyboard and buttons', () => {
  it('pick up, move, resize, drop — announced, focus stays on the handle', async () => {
    const calls = setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    const h = handle('a');
    h.focus();
    fireEvent.keyDown(h, { key: ' ' });
    expect(h.getAttribute('aria-pressed')).toBe('true');
    const live = screen.getByTestId('dash-live');
    expect(live.getAttribute('aria-live')).toBe('polite');
    expect(live.textContent).toContain('Picked up.');
    expect(live.textContent).toContain('column 1, row 1, width 3, height 2');
    fireEvent.keyDown(h, { key: 'ArrowRight' });
    fireEvent.keyDown(h, { key: 'ArrowDown', shiftKey: true });
    expect(live.textContent).toBe('Widget Latency, column 2, row 1, width 3, height 3.');
    fireEvent.keyDown(handle('a'), { key: 'Enter' });
    expect(live.textContent).toContain('Dropped.');
    await waitFor(() => expect(document.activeElement).toBe(handle('a')));
    expect(handle('a').getAttribute('aria-pressed')).toBe('false');
    const put = await saveAndGetBody(calls);
    expect(
      (put.body as { definition: DashboardDefinition }).definition.widgets.find(
        (w) => w.id === 'a',
      ),
    ).toMatchObject({ x: 1, y: 0, w: 3, h: 3 });
  });

  it('Escape cancels a keyboard move', async () => {
    setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    const h = handle('b');
    fireEvent.keyDown(h, { key: ' ' });
    fireEvent.keyDown(h, { key: 'ArrowRight' });
    expect(place('b')).toEqual(['5 / span 3', '1 / span 2']);
    fireEvent.keyDown(handle('b'), { key: 'Escape' });
    expect(place('b')).toEqual(['4 / span 3', '1 / span 2']);
    expect(screen.getByTestId('dash-live').textContent).toContain('Move cancelled.');
  });

  it('Hebrew announcements; ArrowLeft moves toward the end edge', async () => {
    await i18n.changeLanguage('he');
    setup({ lang: 'he' });
    editor();
    await screen.findAllByTestId('edit-frame');
    await waitFor(() => expect(i18n.language).toBe('he'));
    const h = handle('a');
    fireEvent.keyDown(h, { key: ' ' });
    fireEvent.keyDown(handle('a'), { key: 'ArrowLeft' });
    expect(place('a')).toEqual(['2 / span 3', '1 / span 2']);
    expect(screen.getByTestId('dash-live').textContent).toContain(
      'עמודה 2, שורה 1, רוחב 3, גובה 2',
    );
  });

  it('the widget menu has the same actions as buttons', async () => {
    setup();
    editor();
    await screen.findAllByTestId('edit-frame');
    const open = (id: string) =>
      fireEvent.click(within(cell(id)).getByRole('button', { name: /Widget menu/ }));
    const choose = (label: string) =>
      fireEvent.click(within(screen.getByTestId('widget-menu')).getByText(label));
    open('a');
    choose('Wider');
    expect(place('a')).toEqual(['1 / span 4', '1 / span 2']);
    open('a');
    choose('To the end of the row');
    expect(place('a')).toEqual(['9 / span 4', '1 / span 2']);
    open('c');
    choose('Half');
    expect(place('c')).toEqual(['1 / span 6', '3 / span 2']);
    open('c');
    choose('Move up');
    expect(place('c')[1]).toBe('1 / span 2');
    open('b');
    choose('Remove widget');
    expect(document.querySelector('[data-cell="b"]')).toBeNull();
    expect(screen.getByText('Widget Latency removed.')).toBeInTheDocument();
  });
});

describe('[dash-D1] editor: guard, save and discard', () => {
  it('without can_edit: back to the view with a message', async () => {
    setup({
      dash: mkDashboard(5, DEF, {
        rights: { can_edit: false, can_delete: false, can_share: false, can_set_team_edit: false },
      }),
    });
    editor();
    expect(await screen.findByText('You cannot edit this dashboard.')).toBeInTheDocument();
    expect(await screen.findByTestId('dash-view')).toBeInTheDocument();
    expect(screen.queryByTestId('dash-editor')).toBeNull();
  });

  function conflictSetup() {
    let puts = 0;
    const theirs = mkDashboard(5, DEF, { name: 'Theirs', revision: 9 });
    const calls = setup({
      put: () =>
        ++puts === 1
          ? {
              status: 409,
              body: {
                error: {
                  code: 'dashboard_changed',
                  message: 'x',
                  details: [
                    {
                      current_revision: 9,
                      updated_by_name: 'dana',
                      updated_at: '2026-11-30T10:42:00Z',
                    },
                  ],
                },
              },
            }
          : { status: 200, body: { ...theirs, revision: 10 } },
    });
    return { calls, theirs };
  }

  it('409: the conflict dialog names who changed it; Overwrite asks, then PUTs on their revision', async () => {
    const { calls } = conflictSetup();
    editor();
    await screen.findAllByTestId('edit-frame');
    fireEvent.change(screen.getByTestId('dash-name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('dash-done'));
    const dlg = await screen.findByTestId('conflict-dialog');
    expect(dlg).toHaveTextContent('dana saved it at');
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('conflict');
    fireEvent.click(within(dlg).getByTestId('conflict-overwrite'));
    const confirm = await screen.findByRole('dialog', { name: 'Overwrite their version?' });
    expect(confirm).toHaveTextContent('The version dana saved at');
    fireEvent.click(within(confirm).getByRole('button', { name: 'Overwrite with mine' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2));
    const second = calls.filter((c) => c.method === 'PUT')[1];
    expect(second.headers['If-Match']).toBe('"9"');
    expect((second.body as { name: string }).name).toBe('Mine');
    expect(await screen.findByTestId('dash-view')).toBeInTheDocument();
  });

  it('409 → Save mine as a copy: a new dashboard of the same owner with my draft', async () => {
    let created: unknown = null;
    mockFetchHeaders(
      dashRoutes({ dashboards: true }, (m, url, body) => {
        if (m === 'GET' && url === '/api/dashboards/5')
          return { status: 200, body: mkDashboard(5, DEF) };
        if (m === 'GET' && url === '/api/dashboards/6')
          return { status: 200, body: mkDashboard(6, DEF, { name: 'Copy of Mine' }) };
        if (m === 'POST' && url.endsWith('/data')) return { status: 200, body: mkData({}) };
        if (m === 'PUT')
          return {
            status: 409,
            body: {
              error: {
                code: 'dashboard_changed',
                message: 'x',
                details: [{ current_revision: 9, updated_by_name: null, updated_at: '' }],
              },
            },
          };
        if (m === 'POST' && url === '/api/dashboards') {
          created = body;
          return { status: 201, body: mkDashboard(6, DEF, { name: 'Copy of Mine' }) };
        }
        return undefined;
      }),
    );
    editor();
    await screen.findAllByTestId('edit-frame');
    fireEvent.change(screen.getByTestId('dash-name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('dash-done'));
    const dlg = await screen.findByTestId('conflict-dialog');
    expect(dlg).toHaveTextContent('Another user saved it at');
    fireEvent.click(within(dlg).getByTestId('conflict-copy'));
    await waitFor(() => expect(created).not.toBeNull());
    expect(created).toEqual({ name: 'Copy of Mine', owner: { kind: 'personal' }, definition: DEF });
    expect(
      await screen.findByText('Your version was saved as “Copy of Mine”.'),
    ).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Copy of Mine' })).toBeInTheDocument();
  });

  it('409 → Reload theirs: their version in the editor, mine dropped', async () => {
    let gets = 0;
    vi.unstubAllGlobals();
    mockFetchHeaders(
      dashRoutes({ dashboards: true }, (m, url) => {
        if (m === 'GET' && url === '/api/dashboards/5')
          return {
            status: 200,
            body:
              ++gets === 1
                ? mkDashboard(5, DEF)
                : mkDashboard(5, DEF, { name: 'Theirs', revision: 9 }),
          };
        if (m === 'POST' && url.endsWith('/data')) return { status: 200, body: mkData({}) };
        if (m === 'PUT')
          return {
            status: 409,
            body: {
              error: {
                code: 'dashboard_changed',
                message: 'x',
                details: [{ current_revision: 9, updated_by_name: 'dana', updated_at: '' }],
              },
            },
          };
        return undefined;
      }),
    );
    editor();
    await screen.findAllByTestId('edit-frame');
    fireEvent.change(screen.getByTestId('dash-name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('dash-done'));
    fireEvent.click(
      within(await screen.findByTestId('conflict-dialog')).getByTestId('conflict-reload'),
    );
    await waitFor(() =>
      expect((screen.getByTestId('dash-name') as HTMLInputElement).value).toBe('Theirs'),
    );
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('editing');
    expect(screen.queryByTestId('conflict-dialog')).toBeNull();
  });

  it('422 marks the widget its details point at', async () => {
    setup({
      put: () => ({
        status: 422,
        body: {
          error: {
            code: 'validation_error',
            message: 'x',
            details: [
              {
                loc: ['body', 'definition', 'widgets', 2, 'options'],
                msg: 'Too long',
                code: 'text_too_long',
              },
            ],
          },
        },
      }),
    });
    editor();
    await screen.findAllByTestId('edit-frame');
    fireEvent.click(screen.getByTestId('dash-done'));
    expect(await within(cell('c')).findByTestId('widget-errors')).toHaveTextContent(
      'The text is longer than 4096 bytes.',
    );
    expect(screen.getByText('Some widgets need attention before saving.')).toBeInTheDocument();
    expect(screen.getByTestId('dash-editor').getAttribute('data-mode')).toBe('editing');
  });

  it('a link while there are changes asks first; Keep editing stays, Leave goes', async () => {
    setup();
    render(
      <DashWrap path="/dashboards/5/edit" pattern="/dashboards/*">
        <>
          <Link to="/dashboards">elsewhere</Link>
          <DashRoutes />
        </>
      </DashWrap>,
    );
    const name = (await screen.findByTestId('dash-name')) as HTMLInputElement;
    fireEvent.change(name, { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByRole('link', { name: 'elsewhere' }));
    let dlg = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    fireEvent.click(within(dlg).getByRole('button', { name: 'Cancel' }));
    expect(screen.getByTestId('dash-editor')).toBeInTheDocument();
    // a modified click (new tab) is not stopped
    const link = screen.getByRole('link', { name: 'elsewhere' });
    const ev = new MouseEvent('click', { bubbles: true, cancelable: true, ctrlKey: true });
    link.dispatchEvent(ev);
    expect(screen.queryByRole('dialog', { name: 'Leave without saving?' })).toBeNull();
    fireEvent.click(link);
    dlg = await screen.findByRole('dialog', { name: 'Leave without saving?' });
    fireEvent.click(within(dlg).getByRole('button', { name: 'Leave' }));
    await waitFor(() => expect(screen.queryByTestId('dash-editor')).toBeNull());
  });

  it('Discard with changes asks first', async () => {
    setup();
    editor();
    const name = (await screen.findByTestId('dash-name')) as HTMLInputElement;
    expect(name.value).toBe('Dash 5');
    expect(name.getAttribute('dir')).toBe('auto');
    fireEvent.change(name, { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByTestId('dash-discard'));
    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('Discard your changes?');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' }));
    expect(await screen.findByTestId('dash-view')).toBeInTheDocument();
  });
});

describe('[dash-D1] editor: palette, settings, pickers, preview (D1-F8)', () => {
  function setupF8() {
    const dash = mkDashboard(5, DEF);
    return mockFetchHeaders(
      dashRoutes({ dashboards: true }, (m, url, body) => {
        if (m === 'GET' && url === '/api/dashboards/5') return { status: 200, body: dash };
        if (m === 'POST' && url === '/api/dashboards/5/data')
          return {
            status: 200,
            body: mkData({ a: ok(valuePayload()), b: ok(valuePayload()), c: ok(null) }),
          };
        if (m === 'POST' && url === '/api/dashboards/data-preview') {
          const ids = (body as { widgets: string[] }).widgets;
          return {
            status: 200,
            body: mkData(
              Object.fromEntries(ids.map((id) => [id, ok(valuePayload({ value: 77 }))])),
              {
                dashboard_id: null,
              },
            ),
          };
        }
        if (url.startsWith('/api/tree'))
          return {
            status: 200,
            body: {
              groups: [
                {
                  id: 1,
                  name: 'HQ',
                  parent_id: null,
                  status: 'up',
                  children: [],
                  devices: [{ id: 7, name: 'core-sw1', sensors: [{ id: 812, name: 'Latency' }] }],
                },
              ],
            },
          };
        if (url === '/api/sensors/812')
          return { status: 200, body: { id: 812, channels: [{ key: 'latency_ms', unit: 'ms' }] } };
        if (m === 'PUT')
          return { status: 200, body: { ...dash, ...(body as object), revision: 4 } };
        return undefined;
      }),
    );
  }

  it('adds a value widget from the palette, configures it with pickers, previews it, saves it', async () => {
    const calls = setupF8();
    editor();
    await screen.findAllByTestId('edit-frame');
    fireEvent.click(screen.getByTestId('dash-add'));
    const pal = await screen.findByTestId('dash-palette');
    fireEvent.click(within(pal).getByText('Value'));
    const sheet = await screen.findByTestId('widget-settings');
    const dev = (await within(sheet).findByTestId('set-device')) as HTMLSelectElement;
    await waitFor(() => expect(dev.options.length).toBe(2));
    fireEvent.change(dev, { target: { value: '7' } });
    fireEvent.click(within(sheet).getByTestId('settings-apply'));
    await waitFor(() => expect(screen.queryByTestId('widget-settings')).toBeNull());
    expect(document.querySelectorAll('[data-testid="edit-frame"]')).toHaveLength(4);
    // the unsaved widget's data comes from data-preview, for that widget only
    await waitFor(
      () => expect(calls.some((c) => c.url === '/api/dashboards/data-preview')).toBe(true),
      {
        timeout: 2000,
      },
    );
    const pv = calls.find((c) => c.url === '/api/dashboards/data-preview')!;
    const newId = (pv.body as { widgets: string[] }).widgets[0];
    expect((pv.body as { widgets: string[] }).widgets).toEqual([newId]);
    await waitFor(() =>
      expect(within(cell(newId)).getByTestId('value-text').textContent).toBe('77 ms'),
    );
    const put = await saveAndGetBody(calls);
    const w = (put.body as { definition: DashboardDefinition }).definition.widgets.find(
      (x) => x.id === newId,
    );
    expect(w).toMatchObject({
      type: 'value',
      x: 0,
      y: 4,
      bind: { sensor: { sensor_id: 812, channel: null } },
    });
  });

  it('?widget=<id> opens that widget’s settings; pickers can be added', async () => {
    setupF8();
    render(
      <DashWrap path="/dashboards/5/edit?widget=c" pattern="/dashboards/*">
        <DashRoutes />
      </DashWrap>,
    );
    const sheet = await screen.findByTestId('widget-settings');
    expect(within(sheet).getByTestId('set-markdown')).toHaveValue('Notes');
    fireEvent.click(within(sheet).getByRole('button', { name: 'Cancel' }));
    fireEvent.click(screen.getByTestId('dash-vars-edit'));
    const vars = await screen.findByTestId('vars-editor');
    fireEvent.click(within(vars).getByTestId('var-add'));
    fireEvent.change(within(vars).getByTestId('var-label'), { target: { value: 'Device' } });
    fireEvent.click(within(vars).getByTestId('vars-apply'));
    await waitFor(() => expect(screen.queryByTestId('vars-editor')).toBeNull());
  });
});
