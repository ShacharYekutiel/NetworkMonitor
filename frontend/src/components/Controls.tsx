import { useEffect, useId, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { Language } from '../api/types';
import { endpoints } from '../api/endpoints';
import { setLanguage } from '../i18n';
import { useAuth } from '../hooks/auth';
import { useTheme, type ThemeChoice } from '../hooks/theme';
import { useLiveCatchingUp, useLiveState } from '../hooks/live';
import { GlobeIcon, MonitorIcon, MoonIcon, SunIcon } from './icons';
import { cx } from './ui';

const LANGUAGES: { code: Language; label: string }[] = [
  { code: 'en', label: 'English' },
  { code: 'he', label: 'עברית' },
];

/** Query key roots whose responses hold text in the request user's language (docs/api.md). */
const SERVER_LANGUAGE_QUERIES = ['overview-map', 'event-rules'] as const;

export function LanguageSwitcher({
  className,
  compact,
}: {
  className?: string;
  /** round 36px button of the top bar (no globe, no caret) */
  compact?: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { user, setUser } = useAuth();
  const qc = useQueryClient();
  const current = (i18n.language === 'he' ? 'he' : 'en') as Language;
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const menuId = useId();

  useEffect(() => {
    if (!open) return;
    const onPointer = (e: MouseEvent) => {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        buttonRef.current?.focus();
      }
    };
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const choose = (lang: Language) => {
    setOpen(false);
    buttonRef.current?.focus();
    if (lang === current) return;
    setLanguage(lang);
    if (user && user.language !== lang) {
      endpoints
        .updateMe({ language: lang })
        .then((r) => {
          setUser(r.user);
          // Words the server writes in the user's stored language (the home map's group
          // subtitles, built-in event rule names) follow once the server has the new one.
          for (const key of SERVER_LANGUAGE_QUERIES) void qc.invalidateQueries({ queryKey: [key] });
        })
        .catch(() => undefined);
    }
  };

  const currentLabel = LANGUAGES.find((l) => l.code === current)?.label ?? current;

  return (
    <div ref={rootRef} className={cx('relative inline-flex text-sm', className)}>
      <button
        ref={buttonRef}
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={menuId}
        aria-label={`${t('common.language')}: ${currentLabel}`}
        className={
          compact
            ? 'num inline-flex h-9 w-9 items-center justify-center rounded-full text-[12px] font-semibold text-chrome-muted transition-colors hover:bg-chrome-field hover:text-chrome-ink'
            : 'inline-flex h-9 items-center gap-1.5 rounded-full bg-chip px-3 text-[13px] font-medium leading-none text-chrome-muted hover:text-chrome-ink'
        }
      >
        {!compact && <GlobeIcon size={15} strokeWidth={1.7} />}
        <span lang={current}>{current === 'he' ? 'עב' : 'EN'}</span>
        {!compact && (
          <svg
            width="10"
            height="10"
            viewBox="0 0 10 10"
            aria-hidden="true"
            className={cx('transition-transform', open && 'rotate-180')}
          >
            <path d="M1 3l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.5" />
          </svg>
        )}
      </button>
      {open && (
        <ul
          id={menuId}
          role="listbox"
          aria-label={t('common.language')}
          className="absolute end-0 top-full z-50 mt-2 min-w-[9rem] overflow-hidden rounded-lg bg-surface-raised p-1.5 text-sm text-ink shadow-pop"
        >
          {LANGUAGES.map((l) => {
            const selected = l.code === current;
            return (
              <li key={l.code} role="option" aria-selected={selected}>
                <button
                  type="button"
                  lang={l.code}
                  dir={l.code === 'he' ? 'rtl' : 'ltr'}
                  onClick={() => choose(l.code)}
                  className={cx(
                    'flex w-full items-center justify-between gap-3 rounded-[10px] px-3 py-2 text-start',
                    selected ? 'bg-nav-active font-medium text-ink' : 'hover:bg-surface-hover',
                  )}
                >
                  <span>{l.label}</span>
                  {selected && <span aria-hidden="true">✓</span>}
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

const NEXT: Record<ThemeChoice, ThemeChoice> = { system: 'light', light: 'dark', dark: 'system' };

export function ThemeToggle() {
  const { t } = useTranslation();
  const { choice, setChoice } = useTheme();
  const Icon = choice === 'dark' ? MoonIcon : choice === 'light' ? SunIcon : MonitorIcon;
  const label = `${t('theme.label')}: ${t(`theme.${choice}`)}`;
  return (
    <button
      type="button"
      onClick={() => setChoice(NEXT[choice])}
      className="inline-flex h-9 w-9 items-center justify-center rounded-full text-chrome-muted transition-colors hover:bg-chrome-field hover:text-chrome-ink"
      title={label}
      aria-label={label}
    >
      <Icon size={20} strokeWidth={1.7} />
    </button>
  );
}

export function ConnectionIndicator() {
  const { t } = useTranslation();
  const live = useLiveState();
  const catchingUp = useLiveCatchingUp();
  // [ws-burst] open, but refetching what the server could not send: shown like connecting
  const state = live === 'open' && catchingUp ? 'resync' : live;
  // No blinking (design system § Effects): the dot colour alone changes, next to its word.
  const color =
    state === 'open'
      ? 'bg-status-up'
      : state === 'connecting' || state === 'resync'
        ? 'bg-status-warning'
        : 'bg-status-down';
  return (
    <span
      className="inline-flex items-center gap-1.5 text-xs font-medium leading-none text-chrome-muted"
      title={t(`live.${state}`)}
      data-testid="ws-indicator"
    >
      <span className={cx('h-[7px] w-[7px] shrink-0 rounded-full', color)} />
      <span className="hidden sm:inline">{t(`live.${state}`)}</span>
    </span>
  );
}

function pad(n: number) {
  return String(n).padStart(2, '0');
}

/** Header clock (local time, 24h, LTR), seconds in a smaller muted size. */
export function HeaderClock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(id);
  }, []);
  return (
    <time
      dir="ltr"
      dateTime={now.toISOString()}
      className="font-mono text-[13px] font-medium leading-none text-chrome-ink"
    >
      {pad(now.getHours())}:{pad(now.getMinutes())}
      <small className="text-[11px] text-chrome-muted">:{pad(now.getSeconds())}</small>
    </time>
  );
}
