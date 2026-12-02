// [dash-D1] The dashboard editor's states (architecture § IT.2.3 "Editor states"): one pure
// reducer. viewing → editing (Edit) → dragging / resizing (a handle) → editing (drop / Escape);
// configuring (a widget's settings); saving → viewing (200) / conflict (409) / editing with field
// errors (422). The draft lives in memory only (owner rule: nothing in browser storage).
import type { Dashboard, DashboardDefinition, DashWidget } from '../../api/dashboards';
import type { MobileDef } from '../../lib/dashGrid';

export type Draft = { name: string; definition: DashboardDefinition };
export type Grab = {
  id: string;
  kind: 'move' | 'resize';
  via: 'pointer' | 'keyboard';
  /** the draft at pick-up: Escape / pointercancel restores it */
  origin: Draft;
};
export type ConflictInfo = {
  current_revision: number;
  updated_by_name: string | null;
  updated_at: string;
};
export type EditorMode =
  'viewing' | 'editing' | 'dragging' | 'resizing' | 'configuring' | 'saving' | 'conflict';
export type EditorState = {
  mode: EditorMode;
  /** the saved dashboard the draft is based on (its revision goes in If-Match) */
  base: Dashboard;
  draft: Draft;
  grab: Grab | null;
  configuring: string | null;
  conflict: ConflictInfo | null;
  /** 422 `details[]` mapped to widget ids ('' = the dashboard itself) */
  errors: Record<string, string[]>;
};

export type EditorAction =
  | { type: 'edit' }
  | { type: 'discard' }
  | { type: 'rename'; name: string }
  | { type: 'grab'; id: string; kind: 'move' | 'resize'; via: 'pointer' | 'keyboard' }
  /** desktop: x / y / w / h of the widgets (a drag preview or a keyboard step) */
  | { type: 'layout'; widgets: DashWidget[] }
  /** phone: order / heights only */
  | { type: 'mobile'; mobile: MobileDef }
  | { type: 'drop' }
  | { type: 'cancel' }
  | { type: 'configure'; id: string }
  | { type: 'closeConfig' }
  | { type: 'updateWidget'; widget: DashWidget }
  | { type: 'addWidget'; widget: DashWidget }
  | { type: 'removeWidget'; id: string }
  | { type: 'definition'; definition: DashboardDefinition }
  | { type: 'save' }
  | { type: 'saved'; dashboard: Dashboard }
  | { type: 'conflict'; info: ConflictInfo }
  | { type: 'fieldErrors'; errors: Record<string, string[]> }
  | { type: 'saveFailed' }
  /** the dashboard as it is now on the server (conflict: reload theirs; a refetch while viewing) */
  | { type: 'rebase'; dashboard: Dashboard; keepDraft: boolean };

export const draftOf = (d: Dashboard): Draft => ({ name: d.name, definition: d.definition });

export function initEditor(base: Dashboard, editing = false): EditorState {
  return {
    mode: editing ? 'editing' : 'viewing',
    base,
    draft: draftOf(base),
    grab: null,
    configuring: null,
    conflict: null,
    errors: {},
  };
}

/** The draft differs from the saved dashboard. */
export function isDirty(s: EditorState): boolean {
  return (
    s.draft.name !== s.base.name ||
    JSON.stringify(s.draft.definition) !== JSON.stringify(s.base.definition)
  );
}

const editable = (s: EditorState) => s.mode !== 'viewing' && s.mode !== 'saving';

function withWidgets(d: Draft, widgets: DashWidget[]): Draft {
  return { ...d, definition: { ...d.definition, widgets } };
}

/** Desktop positions of `layout` applied to the draft's widgets (options and binds untouched). */
function applyLayout(d: Draft, layout: DashWidget[]): Draft {
  const pos = new Map(layout.map((w) => [w.id, w]));
  return withWidgets(
    d,
    layout.length === d.definition.widgets.length
      ? layout.map((p) => {
          const w = d.definition.widgets.find((x) => x.id === p.id)!;
          return { ...w, x: p.x, y: p.y, w: p.w, h: p.h };
        })
      : d.definition.widgets.map((w) => {
          const p = pos.get(w.id);
          return p ? { ...w, x: p.x, y: p.y, w: p.w, h: p.h } : w;
        }),
  );
}

export function editorReducer(s: EditorState, a: EditorAction): EditorState {
  switch (a.type) {
    case 'edit':
      return s.mode === 'viewing'
        ? { ...s, mode: 'editing', draft: draftOf(s.base), errors: {} }
        : s;
    case 'discard':
      return { ...initEditor(s.base) };
    case 'rename':
      return editable(s) ? { ...s, draft: { ...s.draft, name: a.name } } : s;
    case 'grab':
      if (s.mode !== 'editing' || !s.draft.definition.widgets.some((w) => w.id === a.id)) return s;
      return {
        ...s,
        mode: a.kind === 'move' ? 'dragging' : 'resizing',
        grab: { id: a.id, kind: a.kind, via: a.via, origin: s.draft },
      };
    case 'layout':
      return editable(s) ? { ...s, draft: applyLayout(s.draft, a.widgets) } : s;
    case 'mobile':
      return editable(s)
        ? { ...s, draft: { ...s.draft, definition: { ...s.draft.definition, mobile: a.mobile } } }
        : s;
    case 'drop':
      return s.grab ? { ...s, mode: 'editing', grab: null } : s;
    case 'cancel':
      return s.grab ? { ...s, mode: 'editing', draft: s.grab.origin, grab: null } : s;
    case 'configure':
      return s.mode === 'editing' ? { ...s, mode: 'configuring', configuring: a.id } : s;
    case 'closeConfig':
      return s.mode === 'configuring' ? { ...s, mode: 'editing', configuring: null } : s;
    case 'updateWidget':
      return editable(s)
        ? withErrorsCleared(
            {
              ...s,
              draft: withWidgets(
                s.draft,
                s.draft.definition.widgets.map((w) => (w.id === a.widget.id ? a.widget : w)),
              ),
            },
            a.widget.id,
          )
        : s;
    case 'addWidget':
      return editable(s)
        ? { ...s, draft: withWidgets(s.draft, [...s.draft.definition.widgets, a.widget]) }
        : s;
    case 'removeWidget': {
      if (!editable(s)) return s;
      const widgets = s.draft.definition.widgets.filter((w) => w.id !== a.id);
      const mobile = s.draft.definition.mobile;
      const heights = Object.fromEntries(
        Object.entries(mobile.heights).filter(([k]) => k !== a.id),
      );
      const order = mobile.order === null ? null : mobile.order.filter((x) => x !== a.id);
      return withErrorsCleared(
        {
          ...s,
          mode: s.configuring === a.id ? 'editing' : s.mode,
          configuring: s.configuring === a.id ? null : s.configuring,
          draft: {
            ...s.draft,
            definition: { ...s.draft.definition, widgets, mobile: { order, heights } },
          },
        },
        a.id,
      );
    }
    case 'definition':
      return editable(s) ? { ...s, draft: { ...s.draft, definition: a.definition } } : s;
    case 'save':
      return s.mode === 'editing' || s.mode === 'configuring'
        ? { ...s, mode: 'saving', configuring: null }
        : s;
    case 'saved':
      return s.mode === 'saving' ? initEditor(a.dashboard) : s;
    case 'conflict':
      return s.mode === 'saving' ? { ...s, mode: 'conflict', conflict: a.info } : s;
    case 'fieldErrors':
      return s.mode === 'saving' ? { ...s, mode: 'editing', errors: a.errors } : s;
    case 'saveFailed':
      return s.mode === 'saving' ? { ...s, mode: 'editing' } : s;
    case 'rebase':
      if (a.keepDraft)
        return {
          ...s,
          base: a.dashboard,
          mode: s.mode === 'conflict' ? 'editing' : s.mode,
          conflict: null,
        };
      return initEditor(a.dashboard, false);
  }
}

function withErrorsCleared(s: EditorState, id: string): EditorState {
  if (!(id in s.errors)) return s;
  const errors = { ...s.errors };
  delete errors[id];
  return { ...s, errors };
}

/**
 * 422 `details[]` of a whole-document save → messages per widget id (`loc` = ["body",
 * "definition", "widgets", i, …]); anything else goes under ''.
 */
export function mapFieldErrors(
  details: { loc?: (string | number)[]; msg?: string; code?: string }[] | null,
  def: DashboardDefinition,
): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const d of details ?? []) {
    const loc = d.loc ?? [];
    const i = loc.indexOf('widgets');
    const idx = i >= 0 ? loc[i + 1] : undefined;
    const id = typeof idx === 'number' && def.widgets[idx] ? def.widgets[idx].id : '';
    // the reason code when there is one (the UI words it), else the server's message
    (out[id] ??= []).push(d.code ?? d.msg ?? '');
  }
  return out;
}
