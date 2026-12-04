import { afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { Popover, popoverLeft } from './kit';

// [1.8.1] owner test round: at 390 px the Ingest status card opened at left -166 px. The kit
// Popover keeps every card inside the viewport (8 px margin), in LTR and RTL.
describe('popoverLeft', () => {
  const vw = 390;
  it('LTR: end-aligned when it fits, shifted right when it would leave on the left', () => {
    // button near the right edge: card ends at the button's right edge
    expect(popoverLeft({ left: 300, right: 380 }, 360, vw, false)).toBe(380 - 360 - 300);
    // button near the left edge (the bug): card would start at -166; it starts at 8 instead
    const a = { left: 100, right: 194 };
    const rel = popoverLeft(a, 360, vw, false);
    expect(a.left + rel).toBe(8);
  });
  it('RTL: start at the button left edge, shifted left when it would leave on the right', () => {
    expect(popoverLeft({ left: 10, right: 90 }, 360, vw, true)).toBe(0);
    const a = { left: 200, right: 290 };
    const rel = popoverLeft(a, 360, vw, true);
    expect(a.left + rel + 360).toBe(vw - 8);
  });
  it('a card as wide as the viewport less margins sits at the margin', () => {
    const a = { left: 150, right: 200 };
    expect(a.left + popoverLeft(a, vw - 16, vw, false)).toBe(8);
    expect(a.left + popoverLeft(a, vw - 16, vw, true)).toBe(8);
  });
});

describe('Popover', () => {
  afterEach(() => {
    vi.restoreAllMocks();
    document.documentElement.dir = '';
    // back to jsdom's own (prototype) getter
    delete (document.documentElement as { clientWidth?: number }).clientWidth;
  });

  for (const dir of ['ltr', 'rtl'] as const) {
    it(`${dir}: the open card gets a left offset inside a 390 px viewport, max-width within it`, () => {
      document.documentElement.dir = dir;
      Object.defineProperty(document.documentElement, 'clientWidth', {
        configurable: true,
        value: 390,
      });
      vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(360);
      // the anchor (wrapper) of a button in the middle-left of the bar
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
        left: 100,
        right: 194,
        top: 10,
        bottom: 42,
        width: 94,
        height: 32,
        x: 100,
        y: 10,
        toJSON: () => ({}),
      });
      render(
        <div dir={dir}>
          <Popover button="Ingest" label="Ingest status" testId="pop">
            body
          </Popover>
        </div>,
      );
      fireEvent.click(screen.getByRole('button', { name: 'Ingest status' }));
      const card = screen.getByTestId('pop');
      const left = parseFloat(card.style.left);
      expect(card.style.right).toBe('auto');
      expect(card.style.maxWidth).toMatch(/calc\(.*100vw.*16px|calc\(.*16px.*100vw/);
      // in viewport coordinates: [8, 390 - 8]
      expect(100 + left).toBeGreaterThanOrEqual(8);
      expect(100 + left + 360).toBeLessThanOrEqual(382);
    });
  }
});
