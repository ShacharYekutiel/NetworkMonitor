// [3b] A small accessible popup menu (role="menu") opened at a point: arrow keys / Home / End /
// type-ahead, Enter or Space to activate, Esc / Tab / outside click / scroll / resize to close.
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { nextMenuIndex, placeMenu, type Point } from '../../lib/treeMenu';
import { cx } from '../ui';

export type ContextMenuEntry =
  | {
      type: 'item';
      key: string;
      label: string;
      icon?: ReactNode;
      danger?: boolean;
      disabled?: boolean;
      title?: string;
    }
  | { type: 'separator'; key: string };

/** Why the menu closed: keyboard / activation return focus to the opener, a click elsewhere does not. */
export type CloseReason = 'escape' | 'tab' | 'select' | 'outside' | 'viewport';

function isRtl(): boolean {
  return (
    typeof document !== 'undefined' &&
    (document.documentElement.dir || getComputedStyle(document.documentElement).direction) === 'rtl'
  );
}

export function ContextMenu({
  anchor,
  label,
  entries,
  onSelect,
  onClose,
  testId = 'context-menu',
}: {
  anchor: Point;
  label: string;
  entries: ContextMenuEntry[];
  onSelect: (key: string) => void;
  onClose: (reason: CloseReason) => void;
  testId?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const itemRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  const items = entries.flatMap((e) => (e.type === 'item' ? [e] : []));
  const [active, setActive] = useState(() => nextMenuIndex(items, -1, 'Home'));
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  // Set once an item is chosen or the menu is dismissed: the parent then moves focus (back to the
  // opener, or to the ☰ button when a dialog closes the sheet), and nothing here may take it back.
  // A hover's focus effect can still be pending at that moment (a continuous event's effects run in
  // a later scheduler task; React flushes them before rendering the click's update), and it focused
  // the hovered item just before that render removed the menu, leaving focus on <body>.
  const done = useRef(false);
  const select = (key: string) => {
    done.current = true;
    onSelect(key);
  };
  const dismiss = (reason: CloseReason) => {
    done.current = true;
    onCloseRef.current(reason);
  };

  // Measure, then place inside the viewport (mirrored in RTL).
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    setPos(
      placeMenu(
        anchor,
        { width: r.width, height: r.height },
        { width: window.innerWidth, height: window.innerHeight },
        isRtl(),
      ),
    );
  }, [anchor, entries.length]);

  const activeRef = useRef(active);
  activeRef.current = active;
  const focusActive = () => {
    const i = activeRef.current;
    if (i >= 0) itemRefs.current[i]?.focus();
    else ref.current?.focus();
  };

  useEffect(() => {
    if (done.current) return;
    focusActive();
  }, [active, pos]);

  useEffect(() => {
    const inside = (e: Event) => !!ref.current?.contains(e.target as Node);
    // Until the user presses a key or a pointer, focus belongs in the menu: the right-clicked row
    // can take focus after the menu's open-focus effect ran (the press's own focus), which left the
    // menu open with focus on the row, where Escape and the arrow keys did nothing.
    let settled = false;
    const onFocusIn = (e: FocusEvent) => {
      if (!done.current && !settled && !inside(e)) focusActive();
    };
    // While the menu is open it owns Escape (and the arrow keys bring focus in), wherever focus is.
    const onKey = (e: KeyboardEvent) => {
      settled = true;
      if (done.current || inside(e)) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        dismiss('escape');
      } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
        e.preventDefault();
        e.stopPropagation();
        focusActive();
      }
    };
    const onPointer = (e: Event) => {
      settled = true;
      if (!inside(e)) dismiss('outside');
    };
    // A scroll that happened while the menu was being opened (the right-clicked row, partly
    // hidden in a long list, is scrolled into view when it takes focus) is reported a frame
    // later; it must not close the menu it led to. Scrolls count once two frames have passed.
    let scrollArmed = false;
    const later =
      typeof requestAnimationFrame === 'function'
        ? (f: () => void) => requestAnimationFrame(f)
        : (f: () => void) => setTimeout(f, 16);
    let cancelled = false;
    later(() => later(() => !cancelled && (scrollArmed = true)));
    const onViewport = (e: Event) => {
      if (e.type === 'scroll' && (!scrollArmed || ref.current?.contains(e.target as Node))) return;
      dismiss('viewport');
    };
    document.addEventListener('focusin', onFocusIn, true);
    document.addEventListener('keydown', onKey, true);
    document.addEventListener('mousedown', onPointer, true);
    document.addEventListener('touchstart', onPointer, true);
    window.addEventListener('resize', onViewport);
    window.addEventListener('blur', onViewport);
    document.addEventListener('scroll', onViewport, true);
    return () => {
      cancelled = true;
      document.removeEventListener('focusin', onFocusIn, true);
      document.removeEventListener('keydown', onKey, true);
      document.removeEventListener('mousedown', onPointer, true);
      document.removeEventListener('touchstart', onPointer, true);
      window.removeEventListener('resize', onViewport);
      window.removeEventListener('blur', onViewport);
      document.removeEventListener('scroll', onViewport, true);
    };
  }, []);

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      dismiss('escape');
      return;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      dismiss('tab');
      return;
    }
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      const it = items[active];
      if (it && !it.disabled) select(it.key);
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const next = nextMenuIndex(items, active, e.key);
    if (next !== active || ['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(e.key)) {
      e.preventDefault();
      setActive(next);
    }
  };

  let index = -1;
  return createPortal(
    <div
      ref={ref}
      role="menu"
      aria-label={label}
      aria-orientation="vertical"
      data-testid={testId}
      tabIndex={-1}
      onKeyDown={onKeyDown}
      onContextMenu={(e) => e.preventDefault()}
      style={{
        position: 'fixed',
        left: pos?.left ?? anchor.x,
        top: pos?.top ?? anchor.y,
        visibility: pos ? 'visible' : 'hidden',
      }}
      // premium (prototype .ctx): translucent blurred card, 34px rows, ink highlight
      className="z-[70] grid max-h-[calc(100vh-8px)] min-w-[240px] max-w-[min(20rem,calc(100vw-8px))] gap-px overflow-y-auto rounded-[14px] bg-[color-mix(in_srgb,var(--surface)_92%,transparent)] p-1.5 text-sm shadow-[0_18px_50px_rgba(0,0,0,0.22),0_0_0_1px_var(--border)] backdrop-blur-[24px] backdrop-saturate-[1.6] focus:outline-none motion-safe:animate-[nm-fade-in_.18s_ease-out]"
    >
      {entries.map((e) => {
        if (e.type === 'separator')
          return <div key={e.key} role="separator" className="mx-2 my-1 border-t border-line" />;
        const i = ++index;
        return (
          <button
            key={e.key}
            ref={(el) => {
              itemRefs.current[i] = el;
            }}
            type="button"
            role="menuitem"
            tabIndex={i === active ? 0 : -1}
            aria-disabled={e.disabled || undefined}
            title={e.title}
            data-danger={e.danger || undefined}
            onMouseMove={() => !e.disabled && i !== active && setActive(i)}
            onClick={() => !e.disabled && select(e.key)}
            className={cx(
              'flex h-[34px] w-full items-center gap-2.5 rounded-[8px] px-2.5 text-start text-sm focus:outline-none',
              e.disabled
                ? 'cursor-default text-ink-subtle'
                : e.danger
                  ? 'text-status-down focus:bg-status-down focus:text-white'
                  : 'text-ink focus:bg-accent focus:text-accent-on',
            )}
          >
            <span className="flex w-4 shrink-0 justify-center" aria-hidden="true">
              {e.icon}
            </span>
            <span className="min-w-0 flex-1 truncate">{e.label}</span>
          </button>
        );
      })}
    </div>,
    document.body,
  );
}
