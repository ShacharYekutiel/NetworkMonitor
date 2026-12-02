// [dash-D1] The dashboard editor (architecture § IT.2.3 editor states, § IT.2.6 grid): drag and
// resize with the pointer on desktop and phone, the keyboard alternative with announcements, the
// same actions as buttons in each widget's menu. Desktop editing writes only x / y / w / h; on a
// phone only `definition.mobile`. The draft is kept in memory only.
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from 'react';
import { Navigate, useNavigate, useParams, useSearchParams } from 'react-router';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import {
  dashApi,
  qkDash,
  type BuiltinBlock,
  type Dashboard,
  type DashWidget,
  type WidgetType,
} from '../../api/dashboards';
import { Palette } from '../../components/dash/palette/Palette';
import { newWidget } from '../../components/dash/palette/defaults';
import { WidgetSettings } from '../../components/dash/settings/WidgetSettings';
import { VariablesEditor } from '../../components/dash/settings/VariablesEditor';
import { EditFrame, type MenuAction } from '../../components/dash/EditFrame';
import { rowsPx } from '../../components/dash/DashGrid';
import type { WidgetCtx } from '../../components/dash/WidgetFrame';
import { DashWidgetView } from '../../components/dash/widgets';
import { l10n, widgetTitle } from '../../components/dash/widgetUtil';
import { Banner } from '../../components/kit';
import { useToast } from '../../components/toast';
import { Button, ConfirmDialog, ErrorBox, Input, Loading, cx } from '../../components/ui';
import { useDashVars } from '../../hooks/dashPrefs';
import { useMinWidth } from '../../hooks/media';
import { useDashboardData, usePreviewData } from '../../hooks/useDashboardData';
import { useGridDrag } from '../../hooks/useGridDrag';
import { useGridKeyboard } from '../../hooks/useGridKeyboard';
import { useInfraT } from '../../i18n/infra';
import {
  bottom,
  gridArea,
  keyStep,
  mobileHeight,
  mobileKeyStep,
  mobileOrder,
  moveTo,
  normalize,
  preset,
  resizeTo,
  COLS,
  type Dir,
} from '../../lib/dashGrid';
import {
  editorReducer,
  initEditor,
  isDirty,
  mapFieldErrors,
  type EditorState,
} from './editorState';
import { PHONE_MAX } from './DashboardView';

/** `/dashboards/:id/edit`: only with `can_edit`, else back to the view with a message. */
export function DashboardEditorPage() {
  const { id } = useParams();
  const n = /^\d+$/.test(id ?? '') ? Number(id) : null;
  const ti = useInfraT();
  const toast = useToast();
  const q = useQuery({
    queryKey: qkDash.one(n ?? 0),
    queryFn: () => dashApi.get(n as number),
    enabled: n !== null,
  });
  const denied = !!q.data && !q.data.rights.can_edit;
  const told = useRef(false);
  useEffect(() => {
    if (denied && !told.current) {
      told.current = true;
      toast.push('error', ti('dash.ed.cannotEdit'));
    }
  }, [denied, toast, ti]);
  if (n === null) return <Navigate to="/dashboards" replace />;
  if (q.isLoading) return <Loading />;
  if (q.error || !q.data)
    return isApiError(q.error) && q.error.status === 404 ? (
      <Navigate to={`/dashboards/${n}`} replace />
    ) : (
      <ErrorBox error={q.error} />
    );
  if (denied) return <Navigate to={`/dashboards/${n}`} replace />;
  return <DashboardEditor key={q.data.id} d={q.data} />;
}

/** The name of a widget for the handle, the menu and the announcements. */
export function useWidgetName() {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  return useCallback(
    (w: DashWidget, data?: Parameters<typeof widgetTitle>[1]) => {
      const own = l10n(w.title, i18n.language);
      if (own) return own;
      if (w.bind && 'builtin' in w.bind) return ti(`dash.block.${w.bind.builtin.block}`);
      return widgetTitle(w, data, i18n.language) || ti(`dash.type.${w.type}`);
    },
    [ti, i18n.language],
  );
}

type Said = { id: string; what: 'grabbed' | 'moved' | 'dropped' | 'cancelled'; n: number };

/** The live-region text for the last keyboard / pointer step (computed from the new state). */
function announcement(
  said: Said | null,
  s: EditorState,
  phone: boolean,
  name: (w: DashWidget) => string,
  ti: (k: string, o?: Record<string, unknown>) => string,
): string {
  if (!said) return '';
  const w = s.draft.definition.widgets.find((x) => x.id === said.id);
  if (!w) return '';
  const order = mobileOrder(s.draft.definition);
  const pos = phone
    ? ti('dash.ed.a.posPhone', {
        name: name(w),
        pos: order.indexOf(w.id) + 1,
        count: order.length,
        h: mobileHeight(s.draft.definition, w.id),
      })
    : ti('dash.ed.a.pos', { name: name(w), x: w.x + 1, y: w.y + 1, w: w.w, h: w.h });
  const lead =
    said.what === 'grabbed'
      ? ti(phone ? 'dash.ed.a.grabbedPhone' : 'dash.ed.a.grabbed')
      : said.what === 'dropped'
        ? ti('dash.ed.a.dropped')
        : said.what === 'cancelled'
          ? ti('dash.ed.a.cancelled')
          : '';
  return lead ? `${lead} ${pos}` : pos;
}

export function DashboardEditor({ d }: { d: Dashboard }) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const [s, dispatch] = useReducer(editorReducer, d, (x) => initEditor(x, true));
  const stateRef = useRef(s);
  stateRef.current = s;
  const phone = !useMinWidth(PHONE_MAX);
  const dir: Dir = i18n.language === 'he' ? 'rtl' : 'ltr';
  const gridRef = useRef<HTMLDivElement>(null);
  const handles = useRef(new Map<string, HTMLButtonElement>());
  const focusAfter = useRef<string | null>(params.get('widget'));
  const [said, setSaid] = useState<Said | null>(null);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const name = useWidgetName();
  const dirty = isDirty(s);

  // the saved widgets' data (layout changes do not change it); unsaved widgets: data-preview (F8)
  const [vars] = useDashVars(d.id);
  const requestVars = useMemo(() => {
    const out: Record<string, number> = {};
    for (const v of d.definition.variables) {
      const x = vars[v.key] ?? v.default;
      if (typeof x === 'number') out[v.key] = x;
    }
    return out;
  }, [d.definition.variables, vars]);
  const { data: saved } = useDashboardData(d.id, d.revision, requestVars);
  // unsaved widgets: their data from POST /api/dashboards/data-preview (D1-F8)
  const preview = usePreviewData(s.draft.definition, d.definition, requestVars);
  const data = useMemo(
    () => (saved ? { ...saved, widgets: { ...saved.widgets, ...preview } } : undefined),
    [saved, preview],
  );
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [varsOpen, setVarsOpen] = useState(false);
  // `?widget=<id>` (the view's "Edit" of a widget): its settings open once
  const asked = useRef(params.get('widget'));
  useEffect(() => {
    const id = asked.current;
    if (!id) return;
    asked.current = null;
    if (d.definition.widgets.some((w) => w.id === id)) dispatch({ type: 'configure', id });
  }, [d.definition.widgets]);
  const addWidget = (type: WidgetType, block?: BuiltinBlock) => {
    const w = newWidget(type, stateRef.current.draft.definition.widgets, block);
    setPaletteOpen(false);
    dispatch({ type: 'addWidget', widget: w });
    dispatch({ type: 'configure', id: w.id });
    focusAfter.current = w.id;
  };

  const announce = useCallback(
    (id: string, what: Said['what']) => setSaid((p) => ({ id, what, n: (p?.n ?? 0) + 1 })),
    [],
  );
  const { start, ghost } = useGridDrag({
    gridRef,
    dir,
    phone,
    getDraft: () => stateRef.current.draft,
    dispatch,
    onDone: (id, how) => announce(id, how === 'drop' ? 'dropped' : 'cancelled'),
  });
  const onKey = useGridKeyboard({
    state: s,
    dispatch,
    dir,
    phone,
    announce: (id, what) => {
      announce(id, what);
      focusAfter.current = id;
    },
  });

  // focus stays on the handle after a move (the element may have moved in the DOM)
  useLayoutEffect(() => {
    const id = focusAfter.current;
    if (!id) return;
    const el = handles.current.get(id);
    if (el) {
      focusAfter.current = null;
      if (document.activeElement !== el) el.focus();
      el.scrollIntoView?.({ block: 'nearest' });
    }
  });

  // leaving with unsaved changes (tab close) asks first; in-app navigation: D1-F9
  useEffect(() => {
    if (!dirty) return;
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', h);
    return () => window.removeEventListener('beforeunload', h);
  }, [dirty]);

  const menu = (w: DashWidget, a: MenuAction) => {
    const def = s.draft.definition;
    const ws = def.widgets;
    focusAfter.current = w.id;
    if (a === 'remove') {
      dispatch({ type: 'removeWidget', id: w.id });
      setSaid(null);
      toast.push('success', ti('dash.ed.a.removed', { name: name(w, data?.widgets[w.id]) }));
      return;
    }
    if (a === 'settings') {
      dispatch({ type: 'configure', id: w.id });
      return;
    }
    if (phone) {
      // phone: order and height only (taller = Shift + ArrowDown, as on the keyboard)
      const steps: Partial<Record<MenuAction, ['ArrowUp' | 'ArrowDown', boolean]>> = {
        moveUp: ['ArrowUp', false],
        moveDown: ['ArrowDown', false],
        taller: ['ArrowDown', true],
        shorter: ['ArrowUp', true],
      };
      const step = steps[a];
      if (step) dispatch({ type: 'mobile', mobile: mobileKeyStep(def, w.id, step[0], step[1]) });
    } else {
      let next: DashWidget[] | readonly DashWidget[];
      if (a === 'moveUp') next = keyStep(ws, w.id, 'ArrowUp', false, 'ltr');
      else if (a === 'moveDown') next = keyStep(ws, w.id, 'ArrowDown', false, 'ltr');
      else if (a === 'moveStart') next = moveTo(ws, w.id, 0, w.y);
      else if (a === 'moveEnd') next = moveTo(ws, w.id, COLS - w.w, w.y);
      else if (a === 'wider') next = resizeTo(ws, w.id, w.w + 1, w.h);
      else if (a === 'narrower') next = resizeTo(ws, w.id, w.w - 1, w.h);
      else if (a === 'taller') next = resizeTo(ws, w.id, w.w, w.h + 1);
      else if (a === 'shorter') next = resizeTo(ws, w.id, w.w, w.h - 1);
      else next = preset(ws, w.id, a);
      dispatch({ type: 'layout', widgets: [...next] });
    }
    announce(w.id, 'moved');
  };

  const save = async () => {
    const cur = stateRef.current;
    dispatch({ type: 'save' });
    try {
      const saved = await dashApi.save(d.id, cur.base.revision, {
        name: cur.draft.name.trim() || cur.base.name,
        definition: cur.draft.definition,
      });
      qc.setQueryData(qkDash.one(d.id), saved);
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
      dispatch({ type: 'saved', dashboard: saved });
      toast.push('success', ti('dash.ed.saved'));
      navigate(`/dashboards/${d.id}`);
    } catch (e) {
      if (isApiError(e) && e.code === 'dashboard_changed') {
        const det = (e.details?.[0] ?? {}) as Record<string, unknown>;
        dispatch({
          type: 'conflict',
          info: {
            current_revision: Number(det.current_revision ?? 0),
            updated_by_name: (det.updated_by_name as string | null) ?? null,
            updated_at: String(det.updated_at ?? ''),
          },
        });
      } else if (isApiError(e) && e.status === 422) {
        dispatch({ type: 'fieldErrors', errors: mapFieldErrors(e.details, cur.draft.definition) });
      } else {
        dispatch({ type: 'saveFailed' });
        toast.push('error', e instanceof Error ? e.message : String(e));
      }
    }
  };

  const ctx: WidgetCtx = {
    canEdit: false,
    variables: d.definition.variables,
    phone,
    editing: true,
  };
  const def = s.draft.definition;
  const grabId = s.grab?.id ?? null;

  // DOM order: frozen while something is picked up (focus and pointer capture stay put)
  const domOrder = useRef<string[]>([]);
  if (!s.grab)
    domOrder.current = phone ? mobileOrder(def) : normalize(def.widgets).map((w) => w.id);
  const byId = new Map(def.widgets.map((w) => [w.id, w]));
  const ordered = [
    ...domOrder.current.filter((id) => byId.has(id)),
    ...def.widgets.map((w) => w.id).filter((id) => !domOrder.current.includes(id)),
  ].map((id) => byId.get(id)!);
  const phoneOrder = mobileOrder(def);

  const frame = (w: DashWidget) => (
    <EditFrame
      id={w.id}
      name={name(w, data?.widgets[w.id])}
      phone={phone}
      grabbed={grabId === w.id}
      dragging={ghost?.id === w.id}
      errors={s.errors[w.id]}
      handleRef={(el) => {
        if (el) handles.current.set(w.id, el);
        else handles.current.delete(w.id);
      }}
      onHandleDown={(e) => start(e, w.id, 'move')}
      onResizeDown={(e) => start(e, w.id, 'resize')}
      onHandleKey={(e) => onKey(e, w.id)}
      onMenu={(a) => menu(w, a)}
    >
      <DashWidgetView widget={w} result={data?.widgets[w.id]} ctx={ctx} />
    </EditFrame>
  );

  const ghostWidget = ghost ? byId.get(ghost.id) : undefined;
  const configuring = s.configuring ? (byId.get(s.configuring) ?? null) : null;
  return (
    <div data-testid="dash-editor" data-mode={s.mode}>
      <div className="mb-5 flex flex-wrap items-end gap-3">
        <label className="grid min-w-[220px] flex-1 gap-1.5 text-[13.5px] text-ink-muted">
          {ti('dash.ed.name')}
          <Input
            dir="auto"
            value={s.draft.name}
            maxLength={128}
            data-testid="dash-name"
            onChange={(e) => dispatch({ type: 'rename', name: e.target.value })}
          />
        </label>
        <Button onClick={() => setPaletteOpen(true)} disabled={!!s.grab} data-testid="dash-add">
          {ti('dash.pal.open')}
        </Button>
        <Button onClick={() => setVarsOpen(true)} disabled={!!s.grab} data-testid="dash-vars-edit">
          {ti('dash.vars.edit')}
        </Button>
        <Button
          variant="ghost"
          onClick={() => (dirty ? setConfirmDiscard(true) : navigate(`/dashboards/${d.id}`))}
          data-testid="dash-discard"
        >
          {ti('dash.ed.discard')}
        </Button>
        <Button
          variant="primary"
          busy={s.mode === 'saving'}
          disabled={!!s.grab}
          onClick={() => void save()}
          data-testid="dash-done"
        >
          {ti('dash.ed.done')}
        </Button>
      </div>

      {s.mode === 'conflict' && (
        <Banner
          tone="warn"
          className="mb-4"
          title={ti('dash.changedElsewhere')}
          actions={
            <Button size="sm" onClick={() => navigate(`/dashboards/${d.id}`)}>
              {ti('dash.ed.discard')}
            </Button>
          }
        />
      )}
      {s.errors[''] && <ErrorBox className="mb-4" error={new Error(s.errors[''].join(' · '))} />}
      {Object.keys(s.errors).some((k) => k) && (
        <Banner tone="down" className="mb-4" title={ti('dash.ed.errors')} />
      )}
      {phone && <p className="mb-3 text-[13px] text-ink-muted">{ti('dash.ed.phoneHint')}</p>}

      <p className="sr-only" aria-live="polite" data-testid="dash-live">
        {announcement(said, s, phone, (w) => name(w, data?.widgets[w.id]), ti)}
      </p>

      {def.widgets.length === 0 ? (
        <p className="rounded-xl border-2 border-dashed border-line p-10 text-center text-ink-muted">
          {ti('dash.ed.emptyGrid')}
        </p>
      ) : phone ? (
        <div
          ref={gridRef}
          data-testid="dash-grid"
          data-layout="edit-phone"
          className="grid grid-cols-1 gap-4"
        >
          {ordered.map((w) => (
            <div
              key={w.id}
              data-cell={w.id}
              className="min-w-0"
              style={{
                height: rowsPx(mobileHeight(def, w.id)),
                order: phoneOrder.indexOf(w.id),
              }}
            >
              {frame(w)}
            </div>
          ))}
        </div>
      ) : (
        <div
          ref={gridRef}
          data-testid="dash-grid"
          data-layout="edit"
          className="grid grid-cols-12 gap-4"
          style={{ gridTemplateRows: `repeat(${bottom(def.widgets) + 4}, 48px)` }}
        >
          {ordered.map((w) => (
            <div key={w.id} data-cell={w.id} className="min-h-0 min-w-0" style={gridArea(w)}>
              {frame(w)}
            </div>
          ))}
        </div>
      )}

      {ghost && ghostWidget && (
        <div
          aria-hidden="true"
          data-testid="drag-ghost"
          className={cx(
            'pointer-events-none fixed z-50 grid place-items-center rounded-xl bg-surface text-[13.5px] font-semibold opacity-90 shadow-[0_18px_60px_rgba(0,0,0,0.25)] outline outline-2 outline-focus',
          )}
          style={{ left: ghost.left, top: ghost.top, width: ghost.width, height: ghost.height }}
        >
          <span dir="auto">{name(ghostWidget, data?.widgets[ghostWidget.id])}</span>
        </div>
      )}

      <Palette open={paletteOpen} onClose={() => setPaletteOpen(false)} onPick={addWidget} />
      {configuring && (
        <WidgetSettings
          key={configuring.id}
          widget={configuring}
          name={name(configuring, data?.widgets[configuring.id])}
          variables={def.variables}
          serverErrors={s.errors[configuring.id]}
          onApply={(w) => {
            dispatch({ type: 'updateWidget', widget: w });
            dispatch({ type: 'closeConfig' });
            focusAfter.current = w.id;
          }}
          onClose={() => {
            dispatch({ type: 'closeConfig' });
            focusAfter.current = configuring.id;
          }}
        />
      )}
      {varsOpen && (
        <VariablesEditor
          variables={def.variables}
          widgets={def.widgets}
          onApply={(variables) => {
            dispatch({
              type: 'definition',
              definition: { ...stateRef.current.draft.definition, variables },
            });
            setVarsOpen(false);
          }}
          onClose={() => setVarsOpen(false)}
        />
      )}
      <ConfirmDialog
        open={confirmDiscard}
        title={ti('dash.ed.discardTitle')}
        message={ti('dash.ed.discardBody')}
        confirmLabel={ti('dash.ed.discard')}
        onConfirm={() => {
          setConfirmDiscard(false);
          dispatch({ type: 'discard' });
          navigate(`/dashboards/${d.id}`);
        }}
        onClose={() => setConfirmDiscard(false)}
      />
    </div>
  );
}
