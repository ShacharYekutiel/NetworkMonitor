import { describe, expect, it } from 'vitest';
import { FLOAT_EDGE, FLOAT_GAP, placeFloating } from './floating';

const rect = (left: number, top: number, width: number, height: number) => ({
  left,
  top,
  width,
  right: left + width,
  bottom: top + height,
});
const VIEW = { width: 1280, height: 900 };

describe('placeFloating', () => {
  it('opens below the field, as wide as it, aligned to the start edge (LTR)', () => {
    const p = placeFloating(rect(100, 200, 240, 40), { height: 300 }, VIEW, {
      rtl: false,
      maxHeight: 288,
    });
    expect(p).toEqual({
      top: 240 + FLOAT_GAP,
      left: 100,
      width: 240,
      maxHeight: 288,
      placement: 'below',
    });
  });

  it('aligns to the right edge in RTL', () => {
    const p = placeFloating(rect(900, 200, 200, 40), { height: 100 }, VIEW, {
      rtl: true,
      maxHeight: 288,
      minWidth: 260,
    });
    expect(p.width).toBe(260);
    expect(p.left + p.width).toBe(1100);
  });

  it('flips above when it does not fit below and there is more room above', () => {
    const p = placeFloating(rect(100, 800, 240, 40), { height: 288 }, VIEW, {
      rtl: false,
      maxHeight: 288,
    });
    expect(p.placement).toBe('above');
    expect(p.top).toBe(800 - FLOAT_GAP - 288);
    expect(p.maxHeight).toBe(288);
  });

  it('stays below and shrinks when the room below is still the larger one', () => {
    const p = placeFloating(
      rect(100, 200, 240, 40),
      { height: 1000 },
      { width: 1280, height: 600 },
      {
        rtl: false,
        maxHeight: 2000,
      },
    );
    expect(p.placement).toBe('below');
    expect(p.maxHeight).toBe(600 - 240 - FLOAT_GAP - FLOAT_EDGE);
  });

  it('is kept inside a phone viewport, LTR and RTL', () => {
    for (const rtl of [false, true]) {
      const p = placeFloating(
        rect(rtl ? -40 : 300, 100, 180, 40),
        { height: 100 },
        { width: 390, height: 844 },
        {
          rtl,
          maxHeight: 288,
          minWidth: 220,
        },
      );
      expect(p.left).toBeGreaterThanOrEqual(FLOAT_EDGE);
      expect(p.left + p.width).toBeLessThanOrEqual(390 - FLOAT_EDGE);
    }
  });

  it('is never wider than the viewport less its edges', () => {
    const p = placeFloating(
      rect(0, 100, 600, 40),
      { height: 100 },
      { width: 390, height: 844 },
      {
        rtl: false,
        maxHeight: 288,
      },
    );
    expect(p.width).toBe(390 - 2 * FLOAT_EDGE);
    expect(p.left).toBe(FLOAT_EDGE);
  });
});
