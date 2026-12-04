// [net-next] e2e 99 "closing the applyTemplate dialog from the sheet tree puts focus on the ☰ button"
// failed now and then in CI (runs 47132505882, 47295617643: the ☰ button "inactive", focus on <body>).
//
// Cause: the menu moved focus to the hovered item in a passive effect. Hovering an item is a
// continuous event; React commits that render in a scheduler task and runs its passive effects in a
// LATER task when the first one used up its time slice (a busy CI machine). A click that lands in
// between runs the menu's onSelect first (which hands focus to the ☰ button), and React then flushes
// the stale effect before it renders the click's update: focus jumped back to the hovered item, which
// that same render removed, and focus fell to <body>. The dialog opened next took <body> as the
// element to return focus to.
//
// These tests recreate that order deterministically: a clock that jumps 10 ms per reading makes the
// scheduler yield after every task, and the click is dispatched once the hover render has committed
// but before its effect has run.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { ContextMenu, type ContextMenuEntry } from './ContextMenu';

const ENTRIES: ContextMenuEntry[] = [
  { type: 'item', key: 'open', label: 'Open' },
  { type: 'item', key: 'edit', label: 'Edit' },
  { type: 'item', key: 'applyTemplate', label: 'Apply template' },
];

/** Like TreeMenuProvider: choosing an item (or Escape) closes the menu and focuses another element. */
function Harness() {
  const [open, setOpen] = useState(true);
  const handOff = () => {
    document.querySelector<HTMLElement>('[data-testid=target]')!.focus();
    setOpen(false);
  };
  return (
    <>
      <button type="button" data-testid="target">
        ☰
      </button>
      {open && (
        <ContextMenu
          anchor={{ x: 10, y: 10 }}
          label="menu"
          entries={ENTRIES}
          onSelect={handOff}
          onClose={handOff}
        />
      )}
    </>
  );
}

const turn = () => new Promise<void>((r) => setImmediate(r));

/** Hover `item` and wait until that render is committed while its passive effects are still pending. */
async function hoverAndStopBeforeEffects(item: HTMLElement) {
  item.dispatchEvent(new MouseEvent('mousemove', { bubbles: true }));
  for (let i = 0; i < 50; i++) {
    await turn();
    const committed = item.tabIndex === 0;
    if (committed && document.activeElement === item)
      throw new Error('the hover effect ran before the window could be used: no race recreated');
    if (committed) return;
  }
  throw new Error('the hover render never committed');
}

describe('ContextMenu: a hover effect still pending when the menu closes does not take focus back', () => {
  const g = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const actEnv = g.IS_REACT_ACT_ENVIRONMENT;
  afterEach(() => {
    g.IS_REACT_ACT_ENVIRONMENT = actEnv;
    vi.restoreAllMocks();
  });

  async function setup() {
    render(<Harness />);
    const items = await screen.findAllByRole('menuitem');
    await waitFor(() => expect(document.activeElement).toBe(items[0]));
    // From here on React runs on the real scheduler (no act()), on a slow clock.
    g.IS_REACT_ACT_ENVIRONMENT = false;
    const now = performance.now.bind(performance);
    let skew = 0;
    vi.spyOn(performance, 'now').mockImplementation(() => now() + (skew += 10));
    return items;
  }

  it('select: focus stays where the selection handler put it', async () => {
    const items = await setup();
    await hoverAndStopBeforeEffects(items[2]);
    items[2].dispatchEvent(new MouseEvent('click', { bubbles: true }));
    for (let i = 0; i < 10; i++) await turn();
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId('target'));
  });

  it('Escape: focus stays where the close handler put it', async () => {
    const items = await setup();
    await hoverAndStopBeforeEffects(items[2]);
    items[0].dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    for (let i = 0; i < 10; i++) await turn();
    expect(screen.queryByRole('menu')).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId('target'));
  });
});
