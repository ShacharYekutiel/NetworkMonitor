// [dash-D1] A widget in edit mode (architecture § IT.2.6): the drag handle (a <button>, 44 × 44 px,
// `touch-action: none`, keyboard pick-up), the title, the "taller than its box" badge, the widget
// menu (the same actions as buttons) and the resize handle at the logical end corner (on a phone:
// the bottom edge, for the height). The widget's content is inert while editing.
import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { cx } from '../ui';
import { useInfraT } from '../../i18n/infra';
import type { Preset } from '../../lib/dashGrid';

export type MenuAction =
  | 'moveUp'
  | 'moveDown'
  | 'moveStart'
  | 'moveEnd'
  | 'wider'
  | 'narrower'
  | 'taller'
  | 'shorter'
  | Preset
  | 'settings'
  | 'remove';

const DESKTOP_ACTIONS: MenuAction[][] = [
  ['moveUp', 'moveDown', 'moveStart', 'moveEnd'],
  ['wider', 'narrower', 'taller', 'shorter'],
  ['full', 'half', 'third', 'quarter'],
  ['settings', 'remove'],
];
const PHONE_ACTIONS: MenuAction[][] = [
  ['moveUp', 'moveDown', 'taller', 'shorter'],
  ['settings', 'remove'],
];

/**
 * The widget menu (kebab): the kit Popover's look, closing after an action, on Escape (focus back
 * on its button) and on a click outside.
 */
function WidgetMenu({
  label,
  children,
}: {
  label: string;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        btn.current?.focus();
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);
  return (
    <div ref={ref} className="relative">
      <button
        ref={btn}
        type="button"
        aria-label={label}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="inline-flex h-9 min-w-9 items-center justify-center rounded-full px-2 text-ink-muted hover:bg-chip hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
      >
        <span aria-hidden="true">⋯</span>
      </button>
      {open && (
        <div
          id={id}
          data-testid="widget-menu"
          className="absolute end-0 top-full z-40 mt-2 w-[min(280px,90vw)] rounded-[20px] bg-surface p-2 text-sm text-ink shadow-[0_18px_60px_rgba(0,0,0,0.18),0_0_0_1px_var(--border)] motion-safe:animate-[nm-pop-in_.3s_cubic-bezier(.32,.72,0,1)]"
        >
          {children(() => setOpen(false))}
        </div>
      )}
    </div>
  );
}

/** Six dots: the grip of a drag handle. */
function Grip() {
  return (
    <span aria-hidden="true" className="grid grid-cols-2 gap-[3px]">
      {Array.from({ length: 6 }, (_, i) => (
        <span key={i} className="h-[3px] w-[3px] rounded-full bg-current" />
      ))}
    </span>
  );
}

export function EditFrame({
  id,
  name,
  phone,
  grabbed,
  dragging,
  errors,
  onHandleDown,
  onResizeDown,
  onHandleKey,
  onMenu,
  handleRef,
  children,
}: {
  id: string;
  name: string;
  phone: boolean;
  /** picked up (keyboard or pointer) */
  grabbed: boolean;
  /** this widget is the one following the pointer (its place shows the drop target) */
  dragging: boolean;
  errors?: string[];
  onHandleDown: (e: React.PointerEvent<HTMLElement>) => void;
  onResizeDown: (e: React.PointerEvent<HTMLElement>) => void;
  onHandleKey: (e: React.KeyboardEvent) => void;
  onMenu: (a: MenuAction) => void;
  handleRef?: (el: HTMLButtonElement | null) => void;
  children: ReactNode;
}) {
  const ti = useInfraT();
  const body = useRef<HTMLDivElement>(null);
  const [taller, setTaller] = useState(false);

  // a badge when the view content is taller than the box (edit mode shows exactly the box)
  useLayoutEffect(() => {
    const el = body.current;
    if (!el) return;
    const check = () => setTaller(el.scrollHeight > el.clientHeight + 1);
    check();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(check);
    ro.observe(el);
    if (el.firstElementChild) ro.observe(el.firstElementChild);
    return () => ro.disconnect();
  }, [children]);

  return (
    <div
      data-testid="edit-frame"
      data-widget-id={id}
      data-grabbed={grabbed || undefined}
      className={cx(
        'relative flex h-full min-h-0 flex-col rounded-xl bg-surface shadow-card',
        grabbed && 'outline outline-2 outline-offset-2 outline-focus',
        dragging && 'opacity-40 outline-dashed',
        !!errors?.length && 'ring-2 ring-status-down',
      )}
    >
      <div className="flex min-w-0 items-center gap-1 border-b border-line pe-1">
        <button
          ref={handleRef}
          type="button"
          data-testid="drag-handle"
          aria-roledescription={ti('dash.ed.handle')}
          aria-label={ti('dash.ed.move', { name })}
          aria-pressed={grabbed}
          onPointerDown={onHandleDown}
          onKeyDown={onHandleKey}
          className="inline-flex h-11 w-11 shrink-0 cursor-grab touch-none select-none items-center justify-center rounded-ss-xl text-ink-muted hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus active:cursor-grabbing"
        >
          <Grip />
        </button>
        <span dir="auto" className="min-w-0 flex-1 truncate text-[13.5px] font-semibold">
          {name}
        </span>
        {taller && (
          <span
            data-testid="taller-badge"
            title={ti('dash.w.taller')}
            className="shrink-0 rounded-full bg-status-warning-soft px-2 text-[11px] font-semibold text-status-warning"
          >
            ↕<span className="sr-only">{ti('dash.w.taller')}</span>
          </span>
        )}
        <WidgetMenu label={ti('dash.ed.menu', { name })}>
          {(close) => (
            <div className="grid gap-1">
              {(phone ? PHONE_ACTIONS : DESKTOP_ACTIONS).map((group, i) => (
                <div
                  key={i}
                  className={cx('grid grid-cols-2 gap-1', i > 0 && 'border-t border-line pt-1')}
                >
                  {group.map((a) => (
                    <button
                      key={a}
                      type="button"
                      data-action={a}
                      onClick={() => {
                        close();
                        onMenu(a);
                      }}
                      className={cx(
                        'rounded-lg px-2.5 py-2 text-start text-[13px] hover:bg-chip focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus',
                        a === 'remove' && 'text-status-down',
                      )}
                    >
                      {ti(`dash.ed.${a}`)}
                    </button>
                  ))}
                </div>
              ))}
            </div>
          )}
        </WidgetMenu>
      </div>
      {errors?.length ? (
        <ul
          className="m-0 list-none bg-status-down-soft px-3 py-1.5 text-[12.5px]"
          data-testid="widget-errors"
        >
          {errors.map((m, i) => (
            <li key={i}>{ti(`dash.code.${m}`, { defaultValue: m })}</li>
          ))}
        </ul>
      ) : null}
      <div ref={body} inert className="min-h-0 flex-1 overflow-hidden">
        {children}
      </div>
      <span
        aria-hidden="true"
        data-testid="resize-handle"
        title={ti('dash.ed.resize', { name })}
        onPointerDown={onResizeDown}
        className={cx(
          'absolute touch-none select-none',
          phone
            ? 'inset-x-0 bottom-0 flex h-11 cursor-ns-resize items-end justify-center pb-1'
            : 'bottom-0 end-0 flex h-11 w-11 cursor-nwse-resize items-end justify-end p-1.5 rtl:cursor-nesw-resize',
        )}
      >
        <span
          className={cx(
            'block text-ink-subtle',
            phone
              ? 'h-1 w-10 rounded-full bg-current'
              : 'h-3 w-3 rounded-ee-[4px] border-b-2 border-e-2 border-current',
          )}
        />
      </span>
    </div>
  );
}
