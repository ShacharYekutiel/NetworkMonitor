import { useEffect, useRef, type ReactNode } from 'react';
import { cx, SEG_TRACK, tabClass, wrapTabClass } from './ui';

/**
 * A row of tabs (role=tablist) under a page header, drawn as the premium segmented control.
 * `wrap`: a long set (Settings) wraps onto further rows as chips, the selected one in ink.
 */
export function TabBar<T extends string>({
  tabs,
  value,
  onChange,
  label,
  render,
  wrap,
  idPrefix,
  testId,
}: {
  tabs: T[];
  value: T;
  onChange: (t: T) => void;
  label: string;
  render: (t: T) => ReactNode;
  wrap?: boolean;
  /**
   * Ids for tab / panel wiring: each tab is `<prefix>-tab-<key>` and controls `<prefix>-panel`
   * (the caller renders `<div role="tabpanel" id="<prefix>-panel" aria-labelledby=…>`).
   */
  idPrefix?: string;
  testId?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  // A row that scrolls sideways keeps the selected tab visible.
  useEffect(() => {
    if (wrap) return;
    const el = ref.current?.querySelector<HTMLElement>('[aria-selected="true"]');
    el?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [value, wrap]);
  return (
    <div
      ref={ref}
      role="tablist"
      aria-label={label}
      data-testid={testId}
      // arrow keys move between tabs (mirrored in RTL), Home / End to the first / last
      onKeyDown={(e) => {
        const i = tabs.indexOf(value);
        const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
        const step =
          e.key === 'ArrowRight' ? (rtl ? -1 : 1) : e.key === 'ArrowLeft' ? (rtl ? 1 : -1) : 0;
        const next =
          e.key === 'Home'
            ? 0
            : e.key === 'End'
              ? tabs.length - 1
              : step
                ? (i + step + tabs.length) % tabs.length
                : -1;
        if (next < 0) return;
        e.preventDefault();
        onChange(tabs[next]);
        requestAnimationFrame(() =>
          ref.current?.querySelectorAll<HTMLElement>('[role="tab"]')[next]?.focus(),
        );
      }}
      className={wrap ? 'flex flex-wrap gap-1.5' : cx(SEG_TRACK, 'flex')}
    >
      {tabs.map((k) => (
        <button
          key={k}
          type="button"
          role="tab"
          id={idPrefix ? `${idPrefix}-tab-${k}` : undefined}
          aria-controls={idPrefix ? `${idPrefix}-panel` : undefined}
          aria-selected={value === k}
          tabIndex={value === k ? 0 : -1}
          data-tab={k}
          onClick={() => onChange(k)}
          className={wrap ? wrapTabClass(value === k) : tabClass(value === k)}
        >
          {render(k)}
        </button>
      ))}
    </div>
  );
}
