// [dash-D1] D1-F11: the rotation of a kiosk screen in its form (feature `dashboards` ON only): which
// dashboards, in which order, and the seconds of each (empty = the screen's `rotation_s`). A
// reorderable list, so it works the same on a phone.
import { useQuery } from '@tanstack/react-query';
import { dashApi, qkDash, type KioskDisplay, type KioskViewport } from '../../api/dashboards';
import { useInfraT } from '../../i18n/infra';
import { RADIO } from '../kit';
import { Button, Field, FieldGroup, Input, Select, cx } from '../ui';

export type RotationRow = { dashboard_id: number; dwell_s: number | null };

/** "10".."3600" (or empty when `optional`) → valid. */
export function secondsValid(v: string, optional = false): boolean {
  if (optional && v.trim() === '') return true;
  const n = Number(v);
  return Number.isInteger(n) && n >= 10 && n <= 3600;
}

export function KioskRotationEditor({
  rows,
  onRows,
  rotationS,
  onRotationS,
  touched,
  display = 'fit',
  onDisplay,
  viewport,
}: {
  rows: RotationRow[];
  onRows: (r: RotationRow[]) => void;
  rotationS: string;
  onRotationS: (v: string) => void;
  touched?: boolean;
  /** [dash-D1] 2026-12-03: a dashboard taller than the screen — scaled to fit / slow scroll */
  display?: KioskDisplay;
  onDisplay?: (d: KioskDisplay) => void;
  /** the size the screen last reported (null: not yet) */
  viewport?: KioskViewport | null;
}) {
  const ti = useInfraT();
  const list = useQuery({ queryKey: qkDash.list(), queryFn: () => dashApi.list() });
  const items = list.data?.items ?? [];
  const nameOf = (id: number) => {
    const d = items.find((x) => x.id === id);
    return d ? (d.owner.kind === 'builtin' ? ti('dash.overview') : d.name) : `#${id}`;
  };
  const move = (i: number, d: -1 | 1) => {
    const next = [...rows];
    [next[i], next[i + d]] = [next[i + d], next[i]];
    onRows(next);
  };
  return (
    <FieldGroup label={ti('dash.kiosk.title')} hint={ti('dash.kiosk.hint')}>
      <div className="grid gap-2" data-testid="kiosk-rotation">
        <ol className="m-0 grid list-none gap-1.5 p-0">
          {rows.map((r, i) => {
            const name = nameOf(r.dashboard_id);
            return (
              <li
                key={`${r.dashboard_id}-${i}`}
                className="flex flex-wrap items-center gap-2 rounded-lg bg-chip px-3 py-2"
                data-testid="rotation-row"
              >
                <span className="num w-5 text-ink-subtle">{i + 1}</span>
                <span dir="auto" className="min-w-0 flex-1 truncate">
                  {name}
                </span>
                <label className="flex items-center gap-1.5 text-[13px] text-ink-muted">
                  {ti('dash.kiosk.dwell')}
                  <Input
                    dir="ltr"
                    type="number"
                    min={10}
                    max={3600}
                    className="!w-24"
                    placeholder={ti('dash.kiosk.dwellDefault')}
                    aria-invalid={
                      !secondsValid(r.dwell_s === null ? '' : String(r.dwell_s), true) || undefined
                    }
                    value={r.dwell_s ?? ''}
                    onChange={(e) =>
                      onRows(
                        rows.map((x, j) =>
                          j === i
                            ? {
                                ...x,
                                dwell_s: e.target.value === '' ? null : Number(e.target.value),
                              }
                            : x,
                        ),
                      )
                    }
                  />
                </label>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={i === 0}
                  aria-label={ti('dash.kiosk.up', { name })}
                  onClick={() => move(i, -1)}
                >
                  ▲
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={i === rows.length - 1}
                  aria-label={ti('dash.kiosk.down', { name })}
                  onClick={() => move(i, 1)}
                >
                  ▼
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={ti('dash.kiosk.remove', { name })}
                  onClick={() => onRows(rows.filter((_, j) => j !== i))}
                >
                  ✕
                </Button>
              </li>
            );
          })}
        </ol>
        <Select
          data-testid="rotation-add"
          aria-label={ti('dash.kiosk.add')}
          value=""
          onChange={(e) =>
            e.target.value &&
            onRows([...rows, { dashboard_id: Number(e.target.value), dwell_s: null }])
          }
        >
          <option value="">{ti('dash.kiosk.choose')}</option>
          {items.map((d) => (
            <option key={d.id} value={d.id}>
              {d.owner.kind === 'builtin' ? ti('dash.overview') : d.name}
            </option>
          ))}
        </Select>
        {rows.length > 0 && (
          <Field
            label={ti('dash.kiosk.seconds')}
            hint={
              touched && !secondsValid(rotationS) ? (
                <span className="text-status-down">{ti('dash.kiosk.badSeconds')}</span>
              ) : (
                ti('dash.kiosk.secondsHint')
              )
            }
          >
            <Input
              dir="ltr"
              type="number"
              min={10}
              max={3600}
              className="!w-32"
              data-testid="rotation-seconds"
              value={rotationS}
              onChange={(e) => onRotationS(e.target.value)}
            />
          </Field>
        )}
        {rows.length > 0 && onDisplay && (
          <fieldset className="m-0 grid min-w-0 gap-2 border-0 p-0" data-testid="kiosk-display">
            <legend className="mb-1.5 p-0 text-[13.5px] text-ink-muted">
              {ti('dash.kiosk.display')}
            </legend>
            {(['fit', 'scroll'] as const).map((d) => (
              <label
                key={d}
                className="flex cursor-pointer items-start gap-2.5 rounded-lg bg-chip px-3 py-2"
              >
                <input
                  type="radio"
                  name="kiosk-display"
                  value={d}
                  data-testid={`kiosk-display-${d}`}
                  className={cx(RADIO, 'mt-0.5 shrink-0')}
                  checked={display === d}
                  onChange={() => onDisplay(d)}
                />
                <span className="grid min-w-0 gap-0.5">
                  <span className="text-[14px] font-medium text-ink">
                    {ti(d === 'fit' ? 'dash.kiosk.fit' : 'dash.kiosk.scroll')}
                  </span>
                  <span className="text-[12.5px] text-ink-muted">
                    {ti(d === 'fit' ? 'dash.kiosk.fitHint' : 'dash.kiosk.scrollHint')}
                  </span>
                </span>
              </label>
            ))}
            <p className="m-0 text-xs text-ink-subtle" data-testid="kiosk-viewport">
              {viewport ? (
                <>
                  {ti('dash.kiosk.viewport')} <bdi dir="ltr">{`${viewport.w}×${viewport.h}`}</bdi>
                </>
              ) : (
                ti('dash.kiosk.viewportUnknown')
              )}
            </p>
          </fieldset>
        )}
      </div>
    </FieldGroup>
  );
}
