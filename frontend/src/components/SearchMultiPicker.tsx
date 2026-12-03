// [1.8.0] A searchable multi-select for long lists (thousands of devices or sensors): the chosen
// items as removable chips, a search box (combobox) and an in-flow list of at most `limit` matches,
// so the page never renders the whole list. Keyboard: arrows move, Enter toggles, Escape closes.
import { useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { matchesQuery } from '../lib/ruleScope';
import { SearchIcon, XIcon } from './icons';
import { CHECKBOX } from './kit';
import { cx, Input } from './ui';

export type PickerOption = {
  id: number;
  label: string;
  /** a second, muted line (e.g. the host or the group) */
  hint?: string;
  /** extra text the search looks at */
  search?: string;
};

const CHIPS_SHOWN = 12;

export function SearchMultiPicker({
  label,
  options,
  value,
  onChange,
  placeholder,
  labelOf,
  limit = 50,
  testId,
  emptyText,
}: {
  /** the accessible name of the group and of the search box */
  label: string;
  options: PickerOption[];
  value: number[];
  onChange: (v: number[]) => void;
  placeholder: string;
  /** the chip text of a chosen id (falls back to the option label, then "#id") */
  labelOf?: (id: number) => ReactNode;
  limit?: number;
  testId?: string;
  /** shown when there is nothing to choose from at all */
  emptyText?: string;
}) {
  const { t } = useTranslation();
  const id = useId();
  const listId = `${id}-list`;
  const box = useRef<HTMLDivElement>(null);
  const [q, setQ] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [allChips, setAllChips] = useState(false);
  const chosen = useMemo(() => new Set(value), [value]);
  const byId = useMemo(() => new Map(options.map((o) => [o.id, o])), [options]);

  const { shown, total } = useMemo(() => {
    const out: PickerOption[] = [];
    let n = 0;
    for (const o of options) {
      if (!matchesQuery(q, o.label, o.hint ?? '', o.search ?? '')) continue;
      n++;
      if (out.length < limit) out.push(o);
    }
    return { shown: out, total: n };
  }, [options, q, limit]);

  const toggle = (oid: number) =>
    onChange(chosen.has(oid) ? value.filter((x) => x !== oid) : [...value, oid]);

  const onKey = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (!open) setOpen(true);
      else setActive((a) => Math.min(a + 1, shown.length - 1));
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === 'Enter') {
      // never submits the form from the search box
      e.preventDefault();
      const o = shown[active];
      if (open && o) toggle(o.id);
      else setOpen(true);
    } else if (e.key === 'Escape' && open) {
      // closes the list, not the dialog
      e.preventDefault();
      e.stopPropagation();
      e.nativeEvent.stopImmediatePropagation();
      setOpen(false);
    } else if (e.key === 'Backspace' && !q && value.length) {
      onChange(value.slice(0, -1));
    }
  };

  const chipText = (cid: number): ReactNode => labelOf?.(cid) ?? byId.get(cid)?.label ?? `#${cid}`;
  const chips = allChips ? value : value.slice(0, CHIPS_SHOWN);
  const activeId = open && shown[active] ? `${id}-o${shown[active].id}` : undefined;

  return (
    <div
      ref={box}
      className="grid gap-2"
      data-testid={testId}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node | null)) setOpen(false);
      }}
    >
      {value.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0" aria-label={label}>
          {chips.map((cid) => (
            <li
              key={cid}
              className="inline-flex max-w-full items-center gap-1 rounded-full bg-accent-soft py-0.5 pe-1 ps-2.5 text-[13px] font-medium text-accent-ink"
              data-testid={testId ? `${testId}-chip` : undefined}
            >
              <bdi dir="auto" className="min-w-0 truncate">
                {chipText(cid)}
              </bdi>
              <button
                type="button"
                className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full hover:bg-surface"
                aria-label={t('ruleScope.remove', { name: byId.get(cid)?.label ?? `#${cid}` })}
                onClick={() => onChange(value.filter((x) => x !== cid))}
              >
                <XIcon size={12} />
              </button>
            </li>
          ))}
          {value.length > CHIPS_SHOWN && (
            <li>
              <button
                type="button"
                className="h-7 rounded-full px-2 text-[13px] font-medium text-accent-ink hover:underline"
                onClick={() => setAllChips((x) => !x)}
                aria-expanded={allChips}
              >
                {allChips
                  ? t('ruleScope.showFewer')
                  : t('ruleScope.showAllChosen', { count: value.length })}
              </button>
            </li>
          )}
          {value.length > 1 && (
            <li>
              <button
                type="button"
                className="h-7 rounded-full px-2 text-[13px] text-ink-muted hover:text-status-down"
                onClick={() => onChange([])}
              >
                {t('ruleScope.clear')}
              </button>
            </li>
          )}
        </ul>
      )}
      {options.length === 0 ? (
        <p className="m-0 text-[13px] text-ink-muted">
          {emptyText ?? t('ruleScope.nothingToPick')}
        </p>
      ) : (
        <div className="relative">
          <SearchIcon
            size={16}
            className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-ink-muted"
          />
          <Input
            type="search"
            role="combobox"
            aria-label={label}
            aria-expanded={open}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={activeId}
            placeholder={placeholder}
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setActive(0);
              setOpen(true);
            }}
            onFocus={() => setOpen(true)}
            onClick={() => setOpen(true)}
            onKeyDown={onKey}
            className="!ps-9"
          />
        </div>
      )}
      {open && options.length > 0 && (
        <div className="overflow-hidden rounded-lg ring-1 ring-inset ring-line">
          <ul
            id={listId}
            role="listbox"
            aria-label={label}
            aria-multiselectable="true"
            className="m-0 max-h-60 list-none overflow-y-auto p-1"
          >
            {shown.map((o, i) => {
              const on = chosen.has(o.id);
              return (
                <li
                  key={o.id}
                  id={`${id}-o${o.id}`}
                  role="option"
                  aria-selected={on}
                  onMouseDown={(e) => e.preventDefault()}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => toggle(o.id)}
                  className={cx(
                    'flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-[14px]',
                    i === active && 'bg-chip',
                  )}
                >
                  <input
                    type="checkbox"
                    tabIndex={-1}
                    aria-hidden="true"
                    readOnly
                    checked={on}
                    className={cx(CHECKBOX, 'pointer-events-none')}
                  />
                  <span className="grid min-w-0">
                    <bdi dir="auto" className="truncate">
                      {o.label}
                    </bdi>
                    {o.hint && (
                      <bdi dir="auto" className="truncate text-xs text-ink-muted">
                        {o.hint}
                      </bdi>
                    )}
                  </span>
                </li>
              );
            })}
            {shown.length === 0 && (
              <li role="presentation" className="px-2 py-2 text-[13px] text-ink-muted">
                {t('ruleScope.noMatch')}
              </li>
            )}
          </ul>
          {total > shown.length && (
            <p
              className="m-0 border-t border-line px-3 py-1.5 text-xs text-ink-muted"
              aria-live="polite"
            >
              {t('ruleScope.showingOf', { shown: shown.length, count: total })}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
