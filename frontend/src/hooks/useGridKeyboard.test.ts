// [dash-D1] D1-F7: keyboard sequences on a drag handle (architecture § IT.2.6 "Keyboard").
import { describe, expect, it } from 'vitest';
import { mkDashboard, mkDefinition, mkWidget } from '../test/dashFixtures';
import { editorReducer, initEditor, type EditorState } from '../pages/dash/editorState';
import { keyAction } from './useGridKeyboard';
import type { Dir } from '../lib/dashGrid';
import { autoScrollStep } from './useGridDrag';

const DEF = mkDefinition([mkWidget('a', 'value', 0, 0, 3, 2), mkWidget('b', 'text', 0, 2, 12, 2)]);
const start = () => initEditor(mkDashboard(5, DEF), true);

/** Presses keys on widget `id`'s handle; returns the final state and what was announced. */
function press(s: EditorState, id: string, keys: string[], dir: Dir = 'ltr', phone = false) {
  const said: string[] = [];
  for (const k of keys) {
    const shift = k.startsWith('Shift+');
    const r = keyAction(s, id, shift ? k.slice(6) : k, shift, dir, phone);
    if (!r) {
      said.push('-');
      continue;
    }
    s = editorReducer(s, r.action);
    said.push(r.what);
  }
  return { s, said };
}
const pos = (s: EditorState, id: string) => {
  const w = s.draft.definition.widgets.find((x) => x.id === id)!;
  return [w.x, w.y, w.w, w.h];
};

describe('[dash-D1] keyboard editing', () => {
  it('Space picks up, arrows move, Space drops (aria-pressed follows the grab)', () => {
    const { s, said } = press(start(), 'a', [' ', 'ArrowRight', 'ArrowRight', 'ArrowDown', ' ']);
    expect(said).toEqual(['grabbed', 'moved', 'moved', 'moved', 'dropped']);
    expect(pos(s, 'a')).toEqual([2, 2, 3, 2]);
    expect(pos(s, 'b')).toEqual([0, 0, 12, 2]);
    expect(s.mode).toBe('editing');
    expect(s.grab).toBeNull();
  });

  it('Enter works like Space; Escape restores the layout at pick-up', () => {
    const { s, said } = press(start(), 'a', ['Enter', 'ArrowRight', 'Shift+ArrowRight', 'Escape']);
    expect(said).toEqual(['grabbed', 'moved', 'moved', 'cancelled']);
    expect(pos(s, 'a')).toEqual([0, 0, 3, 2]);
  });

  it('RTL: ArrowLeft goes toward the end edge (logical x + 1); Shift+ArrowLeft widens', () => {
    const { s } = press(
      start(),
      'a',
      [' ', 'ArrowLeft', 'ArrowLeft', 'Shift+ArrowLeft', ' '],
      'rtl',
    );
    expect(pos(s, 'a')).toEqual([2, 0, 4, 2]);
    const ltr = press(start(), 'a', [' ', 'ArrowLeft', ' '], 'ltr').s;
    expect(pos(ltr, 'a')).toEqual([0, 0, 3, 2]); // already at the start edge
  });

  it('Shift + Up / Down change the height', () => {
    const { s } = press(start(), 'a', [
      ' ',
      'Shift+ArrowDown',
      'Shift+ArrowDown',
      'Shift+ArrowUp',
      ' ',
    ]);
    expect(pos(s, 'a')).toEqual([0, 0, 3, 3]);
  });

  it('keys before a pick-up are not ours (Tab and arrows keep their default)', () => {
    const { said } = press(start(), 'a', ['ArrowRight', 'Tab', 'Escape']);
    expect(said).toEqual(['-', '-', '-']);
    // not ours either while another widget is grabbed, or after a pointer pick-up
    const g = editorReducer(start(), { type: 'grab', id: 'b', kind: 'move', via: 'keyboard' });
    expect(keyAction(g, 'a', 'ArrowRight', false, 'ltr', false)).toBeNull();
    const p = editorReducer(start(), { type: 'grab', id: 'a', kind: 'move', via: 'pointer' });
    expect(keyAction(p, 'a', 'ArrowRight', false, 'ltr', false)).toBeNull();
    expect(keyAction(g, 'b', 'x', false, 'ltr', false)).toBeNull();
  });

  it('phone: Up / Down move in the order, Shift changes the height, Left / Right do nothing', () => {
    const { s, said } = press(
      start(),
      'b',
      [' ', 'ArrowUp', 'Shift+ArrowDown', 'ArrowLeft', ' '],
      'ltr',
      true,
    );
    expect(said).toEqual(['grabbed', 'moved', 'moved', 'moved', 'dropped']);
    expect(s.draft.definition.mobile).toEqual({ order: ['b', 'a'], heights: { b: 3 } });
    expect(s.draft.definition.widgets).toEqual(DEF.widgets); // the desktop layout is untouched
  });

  it('auto-scroll speed grows toward the edges', () => {
    expect(autoScrollStep(400, 800)).toBe(0);
    expect(autoScrollStep(0, 800)).toBe(-18);
    expect(autoScrollStep(24, 800)).toBe(-9);
    expect(autoScrollStep(800, 800)).toBe(18);
    expect(autoScrollStep(-50, 800)).toBe(-18);
  });
});
