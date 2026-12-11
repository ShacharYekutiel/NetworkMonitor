// [1.10.0 search] A table value that adds itself to the search (architecture § 15.2.29 "From any
// table"): click → `field = value`, Alt-click → `NOT field = value`; keyboard: Enter (or Space) on
// the focused value opens a small menu "Add to filter" / "Exclude". Outside a search (no
// provider: the device scope) it renders its content as is.
import {
  createContext,
  useContext,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from 'react';
import { useTranslation } from 'react-i18next';
import type { PickTerm } from '../../lib/flowFilter';
import { cx } from '../ui';

export type FilterPick = (terms: readonly PickTerm[], negated: boolean) => void;

const PickCtx = createContext<FilterPick | null>(null);

export function FilterPickProvider({
  onPick,
  children,
}: {
  onPick: FilterPick;
  children: ReactNode;
}) {
  return <PickCtx.Provider value={onPick}>{children}</PickCtx.Provider>;
}

export function useFilterPick(): FilterPick | null {
  return useContext(PickCtx);
}

/** The tooltip / aria text of a value: what a click and an Alt-click do. */
function useHint(terms: readonly PickTerm[]) {
  const { t } = useTranslation();
  const what = terms.map(([f, v]) => `${f} = ${v}`).join(' AND ');
  return t('awsFlow.search.valueHint', { term: what });
}

export function FilterValue({
  terms,
  children,
  className,
  testId,
}: {
  /** the terms this value adds (an application row: port and protocol) */
  terms: readonly PickTerm[] | null;
  children: ReactNode;
  className?: string;
  testId?: string;
}) {
  const { t } = useTranslation();
  const pick = useFilterPick();
  const [open, setOpen] = useState(false);
  // fixed position: the tables scroll inside their cards, a menu there would be clipped
  const [at, setAt] = useState<{ top: number; left?: number; right?: number }>({ top: 0 });
  const ref = useRef<HTMLSpanElement>(null);
  const menuId = useId();
  const hint = useHint(terms ?? []);
  useEffect(() => {
    if (!open) return;
    ref.current?.querySelector<HTMLButtonElement>('[role="menuitem"]')?.focus();
    const onDown = (e: globalThis.MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);
  if (!pick || !terms?.length) return <>{children}</>;
  const close = () => {
    setOpen(false);
    ref.current?.querySelector<HTMLButtonElement>('[data-filter-value]')?.focus();
  };
  const onClick = (e: MouseEvent) => {
    e.stopPropagation();
    pick(terms, e.altKey);
  };
  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      e.stopPropagation();
      const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
      const rtl = document.documentElement.dir === 'rtl';
      setAt(
        rtl
          ? { top: r.bottom + 4, right: window.innerWidth - r.right }
          : { top: r.bottom + 4, left: r.left },
      );
      setOpen(true);
    }
  };
  const choose = (negated: boolean) => {
    pick(terms, negated);
    close();
  };
  return (
    <span ref={ref} className="relative inline-flex min-w-0 max-w-full">
      <button
        type="button"
        data-filter-value={terms.map(([f, v]) => `${f}=${v}`).join('&')}
        data-testid={testId}
        className={cx(
          'min-w-0 max-w-full truncate rounded-sm text-start underline decoration-dotted decoration-ink-subtle underline-offset-2 hover:text-accent-ink hover:decoration-accent-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent',
          className,
        )}
        title={hint}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={onClick}
        onKeyDown={onKey}
      >
        {children}
      </button>
      {open && (
        <span
          id={menuId}
          role="menu"
          aria-label={hint}
          style={{ position: 'fixed', ...at }}
          className="z-50 flex min-w-[10rem] flex-col rounded-md border border-line bg-surface py-1 text-sm shadow-card"
          onKeyDown={(e) => {
            if (e.key === 'Escape') {
              e.stopPropagation();
              close();
            }
            if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
              e.preventDefault();
              const items = Array.from(
                ref.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? [],
              );
              const i = items.indexOf(document.activeElement as HTMLButtonElement);
              items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus();
            }
          }}
        >
          <button
            type="button"
            role="menuitem"
            className="px-3 py-1.5 text-start hover:bg-chip focus:bg-chip"
            onClick={(e) => {
              e.stopPropagation();
              choose(false);
            }}
          >
            {t('awsFlow.search.addToFilter')}
          </button>
          <button
            type="button"
            role="menuitem"
            className="px-3 py-1.5 text-start hover:bg-chip focus:bg-chip"
            onClick={(e) => {
              e.stopPropagation();
              choose(true);
            }}
          >
            {t('awsFlow.search.exclude')}
          </button>
        </span>
      )}
    </span>
  );
}
