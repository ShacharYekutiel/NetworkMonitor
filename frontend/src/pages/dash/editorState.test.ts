// [dash-D1] D1-F7: the editor's state machine (architecture § IT.2.3 "Editor states").
import { describe, expect, it } from 'vitest';
import { mkDashboard, mkDefinition, mkWidget } from '../../test/dashFixtures';
import { moveTo } from '../../lib/dashGrid';
import {
  editorReducer,
  initEditor,
  isDirty,
  mapFieldErrors,
  type EditorState,
} from './editorState';

const DEF = mkDefinition(
  [
    mkWidget('a', 'value', 0, 0, 6, 2),
    mkWidget('b', 'value', 6, 0, 6, 2),
    mkWidget('c', 'text', 0, 2, 12, 2),
  ],
  { mobile: { order: ['c', 'a'], heights: { a: 3, c: 4 } } },
);
const D = mkDashboard(5, DEF);
const run = (s: EditorState, ...as: Parameters<typeof editorReducer>[1][]) =>
  as.reduce(editorReducer, s);

describe('[dash-D1] editor states', () => {
  it('viewing → editing → viewing (discard)', () => {
    const v = initEditor(D);
    expect(v.mode).toBe('viewing');
    const e = editorReducer(v, { type: 'edit' });
    expect(e.mode).toBe('editing');
    expect(isDirty(e)).toBe(false);
    const r = editorReducer(e, { type: 'rename', name: 'New' });
    expect(isDirty(r)).toBe(true);
    expect(editorReducer(r, { type: 'discard' })).toEqual(initEditor(D));
    // nothing changes while viewing
    expect(editorReducer(v, { type: 'rename', name: 'x' })).toBe(v);
    expect(editorReducer(e, { type: 'edit' })).toBe(e);
  });

  it('dragging: preview from the origin, drop keeps it, Escape restores it', () => {
    const e = initEditor(D, true);
    const g = editorReducer(e, { type: 'grab', id: 'c', kind: 'move', via: 'pointer' });
    expect(g.mode).toBe('dragging');
    expect(g.grab?.origin).toBe(e.draft);
    const p1 = editorReducer(g, { type: 'layout', widgets: moveTo(DEF.widgets, 'c', 0, 0) });
    const p2 = editorReducer(p1, { type: 'layout', widgets: moveTo(DEF.widgets, 'c', 0, 5) });
    expect(p2.draft.definition.widgets.find((w) => w.id === 'c')!.y).toBe(2); // compacted, not cumulative
    const dropped = editorReducer(p1, { type: 'drop' });
    expect(dropped.mode).toBe('editing');
    expect(dropped.grab).toBeNull();
    expect(dropped.draft.definition.widgets.find((w) => w.id === 'c')!.y).toBe(0);
    expect(isDirty(dropped)).toBe(true);
    const cancelled = editorReducer(p1, { type: 'cancel' });
    expect(cancelled.draft).toBe(e.draft);
    expect(isDirty(cancelled)).toBe(false);
    // the preview keeps binds, titles and options
    expect(p1.draft.definition.widgets.find((w) => w.id === 'c')!.options).toEqual(
      DEF.widgets[2].options,
    );
  });

  it('resizing; a grab only from editing and of an existing widget; drop / cancel without a grab do nothing', () => {
    const e = initEditor(D, true);
    expect(editorReducer(e, { type: 'grab', id: 'a', kind: 'resize', via: 'keyboard' }).mode).toBe(
      'resizing',
    );
    expect(editorReducer(e, { type: 'grab', id: 'zz', kind: 'move', via: 'pointer' })).toBe(e);
    expect(
      editorReducer(initEditor(D), { type: 'grab', id: 'a', kind: 'move', via: 'pointer' }).mode,
    ).toBe('viewing');
    expect(editorReducer(e, { type: 'drop' })).toBe(e);
    expect(editorReducer(e, { type: 'cancel' })).toBe(e);
  });

  it('phone edits write only `mobile`; desktop edits only x / y / w / h', () => {
    const e = initEditor(D, true);
    const m = editorReducer(e, {
      type: 'mobile',
      mobile: { order: ['a', 'c'], heights: { a: 5 } },
    });
    expect(m.draft.definition.widgets).toBe(e.draft.definition.widgets);
    expect(m.draft.definition.mobile).toEqual({ order: ['a', 'c'], heights: { a: 5 } });
    const l = editorReducer(e, { type: 'layout', widgets: moveTo(DEF.widgets, 'b', 0, 0) });
    expect(l.draft.definition.mobile).toBe(e.draft.definition.mobile);
  });

  it('configuring; add / update / remove widgets (remove drops its phone entries)', () => {
    const e = initEditor(D, true);
    const c = editorReducer(e, { type: 'configure', id: 'a' });
    expect(c).toMatchObject({ mode: 'configuring', configuring: 'a' });
    expect(editorReducer(c, { type: 'closeConfig' })).toMatchObject({
      mode: 'editing',
      configuring: null,
    });
    expect(editorReducer(e, { type: 'closeConfig' })).toBe(e);
    const r = editorReducer(c, { type: 'removeWidget', id: 'a' });
    expect(r.mode).toBe('editing');
    expect(r.draft.definition.mobile).toEqual({ order: ['c'], heights: { c: 4 } });
    const add = editorReducer(e, { type: 'addWidget', widget: mkWidget('d', 'text', 0, 4, 3, 2) });
    expect(add.draft.definition.widgets.map((w) => w.id)).toEqual(['a', 'b', 'c', 'd']);
    const upd = editorReducer(add, {
      type: 'updateWidget',
      widget: { ...mkWidget('d', 'text', 0, 4, 3, 2), options: { markdown: 'x' } },
    });
    expect(upd.draft.definition.widgets[3].options).toEqual({ markdown: 'x' });
    const def = editorReducer(e, { type: 'definition', definition: mkDefinition([]) });
    expect(def.draft.definition.widgets).toEqual([]);
  });

  it('saving → viewing (200), conflict (409), editing with field errors (422), editing (failure)', () => {
    const e = run(initEditor(D, true), { type: 'rename', name: 'X' });
    const s = editorReducer(e, { type: 'save' });
    expect(s.mode).toBe('saving');
    expect(editorReducer(s, { type: 'rename', name: 'Y' })).toBe(s); // frozen while saving
    const saved = mkDashboard(5, DEF, { name: 'X', revision: 4 });
    expect(editorReducer(s, { type: 'saved', dashboard: saved })).toEqual(initEditor(saved));
    const info = {
      current_revision: 9,
      updated_by_name: 'dana',
      updated_at: '2026-11-30T10:00:00Z',
    };
    const c = editorReducer(s, { type: 'conflict', info });
    expect(c).toMatchObject({ mode: 'conflict', conflict: info });
    const f = editorReducer(s, { type: 'fieldErrors', errors: { a: ['bad'] } });
    expect(f).toMatchObject({ mode: 'editing', errors: { a: ['bad'] } });
    // editing the widget clears its errors
    expect(editorReducer(f, { type: 'updateWidget', widget: DEF.widgets[0] }).errors).toEqual({});
    expect(editorReducer(s, { type: 'saveFailed' }).mode).toBe('editing');
    expect(editorReducer(e, { type: 'saved', dashboard: saved })).toBe(e);
    expect(editorReducer(e, { type: 'conflict', info })).toBe(e);
    expect(editorReducer(initEditor(D), { type: 'save' }).mode).toBe('viewing');
  });

  it('rebase: keep my draft on their revision, or take theirs', () => {
    const e = run(
      initEditor(D, true),
      { type: 'rename', name: 'Mine' },
      { type: 'save' },
      {
        type: 'conflict',
        info: { current_revision: 9, updated_by_name: 'dana', updated_at: '' },
      },
    );
    const theirs = mkDashboard(5, DEF, { name: 'Theirs', revision: 9 });
    const keep = editorReducer(e, { type: 'rebase', dashboard: theirs, keepDraft: true });
    expect(keep).toMatchObject({ mode: 'editing', conflict: null });
    expect(keep.base.revision).toBe(9);
    expect(keep.draft.name).toBe('Mine');
    expect(editorReducer(e, { type: 'rebase', dashboard: theirs, keepDraft: false })).toEqual(
      initEditor(theirs),
    );
  });

  it('maps 422 details to widgets', () => {
    expect(
      mapFieldErrors(
        [
          {
            loc: ['body', 'definition', 'widgets', 1, 'w'],
            msg: 'x + w must be at most 12',
            code: 'widget_out_of_grid',
          },
          { loc: ['body', 'name'], msg: 'too long' },
          { loc: ['body', 'definition', 'widgets', 7], code: 'invalid_value' },
        ],
        DEF,
      ),
    ).toEqual({ b: ['x + w must be at most 12'], '': ['too long', 'invalid_value'] });
    expect(mapFieldErrors(null, DEF)).toEqual({});
  });
});
