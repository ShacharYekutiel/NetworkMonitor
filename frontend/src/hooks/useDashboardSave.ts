// [dash-D1] D1-F9: saving the editor's draft (architecture § IT.2.3): PUT with If-Match of the
// revision the draft is based on; 200 → viewing, 409 dashboard_changed → the conflict choices
// (reload theirs, save mine as a copy, overwrite), 422 → field errors on the widgets.
import { useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../api/client';
import { dashApi, qkDash, type Dashboard, type DashboardOwnerInput } from '../api/dashboards';
import { useToast } from '../components/toast';
import { useInfraT } from '../i18n/infra';
import { mapFieldErrors, type EditorAction, type EditorState } from '../pages/dash/editorState';

export function ownerInput(d: Pick<Dashboard, 'owner'>): DashboardOwnerInput {
  return d.owner.kind === 'team'
    ? { kind: 'team', team_id: d.owner.team_id }
    : { kind: 'personal' };
}

export function useDashboardSave({
  state,
  dispatch,
  leave,
}: {
  /** a getter: the state at the moment of the call */
  state: () => EditorState;
  dispatch: (a: EditorAction) => void;
  /** a navigation by code (the unsaved-changes guard is disarmed first) */
  leave: (to: string) => void;
}) {
  const ti = useInfraT();
  const toast = useToast();
  const qc = useQueryClient();

  const done = (saved: Dashboard) => {
    qc.setQueryData(qkDash.one(saved.id), saved);
    void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
    dispatch({ type: 'saved', dashboard: saved });
    toast.push('success', ti('dash.ed.saved'));
    leave(`/dashboards/${saved.id}`);
  };

  const failed = (e: unknown) => {
    const cur = state();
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
  };

  const put = async (revision: number) => {
    const cur = state();
    try {
      done(
        await dashApi.save(cur.base.id, revision, {
          name: cur.draft.name.trim() || cur.base.name,
          definition: cur.draft.definition,
        }),
      );
    } catch (e) {
      failed(e);
    }
  };

  /** Done. */
  const save = async () => {
    dispatch({ type: 'save' });
    await put(state().base.revision);
  };

  /** Conflict → "Overwrite": PUT again on their revision. */
  const overwrite = async () => {
    const c = state().conflict;
    if (!c) return;
    dispatch({ type: 'rebase', dashboard: state().base, keepDraft: true });
    dispatch({ type: 'save' });
    await put(c.current_revision);
  };

  /** Conflict → "Save mine as a copy": a new dashboard of the same owner with my draft. */
  const saveCopy = async () => {
    const cur = state();
    try {
      const name = ti('dash.copyName', { name: cur.draft.name.trim() || cur.base.name });
      const c = await dashApi.create({
        name: name.slice(0, 128),
        owner: ownerInput(cur.base),
        definition: cur.draft.definition,
      });
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
      toast.push('success', ti('dash.conflict.copied', { name: c.name }));
      leave(`/dashboards/${c.id}`);
    } catch (e) {
      toast.push('error', e instanceof Error ? e.message : String(e));
    }
  };

  /** Conflict → "Reload theirs": their version, still in edit mode; mine is dropped. */
  const reload = async () => {
    try {
      const theirs = await dashApi.get(state().base.id);
      qc.setQueryData(qkDash.one(theirs.id), theirs);
      dispatch({ type: 'rebase', dashboard: theirs, keepDraft: false });
      dispatch({ type: 'edit' });
      toast.push('success', ti('dash.conflict.reloaded'));
    } catch (e) {
      toast.push('error', e instanceof Error ? e.message : String(e));
    }
  };

  return { save, overwrite, saveCopy, reload };
}
