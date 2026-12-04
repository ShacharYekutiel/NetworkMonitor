// [infra-S1] Windowed rows: only the rows in view (plus overscan) are rendered; spacers keep the
// scroll height of the whole list.
import { describe, expect, it } from 'vitest';
import { FALLBACK_VIEWPORT, windowRange } from './useWindowedRows';

describe('[infra-S1] windowRange', () => {
  it('renders the first screen plus the overscan at the top', () => {
    const w = windowRange(0, 480, 48, 1000, 8);
    expect(w.start).toBe(0);
    // 10 rows in view + 1 partly visible + 8 overscan below
    expect(w.end).toBe(19);
    expect(w.padStart).toBe(0);
    expect(w.padEnd).toBe((1000 - 19) * 48);
  });

  it('moves with the scroll position and keeps the total height', () => {
    const w = windowRange(48 * 500, 480, 48, 1000, 8);
    expect(w.start).toBe(492);
    expect(w.end).toBe(519);
    expect(w.padStart + (w.end - w.start) * 48 + w.padEnd).toBe(1000 * 48);
  });

  it('stops at the end of the list', () => {
    const w = windowRange(48 * 2000, 480, 48, 1000, 8);
    expect(w.end).toBe(1000);
    expect(w.padEnd).toBe(0);
    expect(w.end - w.start).toBeLessThan(30);
  });

  it('renders a bounded window of 1 000 rows before the container is measured', () => {
    const w = windowRange(0, 0, 48, 1000, 8);
    expect(w.end).toBe(Math.ceil(FALLBACK_VIEWPORT / 48) + 1 + 8);
  });

  it('handles an empty list and a short list', () => {
    expect(windowRange(0, 480, 48, 0, 8)).toEqual({ start: 0, end: 0, padStart: 0, padEnd: 0 });
    expect(windowRange(0, 480, 48, 5, 8)).toEqual({ start: 0, end: 5, padStart: 0, padEnd: 0 });
  });
});
