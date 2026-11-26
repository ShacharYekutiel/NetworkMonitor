import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { asEnum } from '../lib/prefs';
import { useAccountPref, usePrefsSignedIn } from './prefs';

export type ThemeChoice = 'system' | 'light' | 'dark';
/**
 * [1.6.0 prefs] The theme follows the account (`theme` preference). This browser keeps the last
 * known value only as a render hint, so the first paint (and the login page, before there is an
 * account) has the right colours; the account value wins once signed in.
 */
export const THEME_KEY = 'netmon.theme';
export const THEME_CHOICES = ['system', 'light', 'dark'] as const;
const asTheme = asEnum<ThemeChoice>(THEME_CHOICES);

type ThemeCtx = {
  choice: ThemeChoice;
  dark: boolean;
  setChoice: (c: ThemeChoice) => void;
  /** @internal ThemeAccountSync: apply the account value / route changes to the account */
  bind?: (persist: ((c: ThemeChoice) => void) | null) => void;
  apply?: (c: ThemeChoice) => void;
};
const Ctx = createContext<ThemeCtx | null>(null);

export function readThemeHint(): ThemeChoice | undefined {
  try {
    return asTheme(localStorage.getItem(THEME_KEY));
  } catch {
    return undefined;
  }
}

function writeThemeHint(c: ThemeChoice): void {
  try {
    localStorage.setItem(THEME_KEY, c);
  } catch {
    /* ignore */
  }
}

function systemDark(): boolean {
  return (
    typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-color-scheme: dark)').matches
  );
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [choice, setChoiceState] = useState<ThemeChoice>(() => readThemeHint() ?? 'system');
  const [sys, setSys] = useState<boolean>(systemDark);
  const persist = useRef<((c: ThemeChoice) => void) | null>(null);

  useEffect(() => {
    const mq = window.matchMedia?.('(prefers-color-scheme: dark)');
    if (!mq) return;
    const h = (e: MediaQueryListEvent) => setSys(e.matches);
    mq.addEventListener('change', h);
    return () => mq.removeEventListener('change', h);
  }, []);

  const dark = choice === 'dark' || (choice === 'system' && sys);
  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark);
  }, [dark]);

  const apply = useCallback((c: ThemeChoice) => {
    setChoiceState(c);
    writeThemeHint(c);
  }, []);
  const value = useMemo<ThemeCtx>(
    () => ({
      choice,
      dark,
      setChoice: (c) => {
        apply(c);
        persist.current?.(c);
      },
      bind: (p) => {
        persist.current = p;
      },
      apply,
    }),
    [choice, dark, apply],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/**
 * [1.6.0 prefs] Inside the auth / preferences providers: shows the account's theme once signed in
 * (an account without one adopts this browser's old choice once) and saves a change to it.
 */
export function ThemeAccountSync() {
  const theme = useContext(Ctx);
  const [acct, setAcct] = useAccountPref<ThemeChoice>('theme', 'system', {
    normalize: asTheme,
    legacy: { read: readThemeHint, write: writeThemeHint },
  });
  const bind = theme?.bind;
  const apply = theme?.apply;
  useEffect(() => {
    bind?.(setAcct);
    return () => bind?.(null);
  }, [bind, setAcct]);
  // signed out the provider already shows (and keeps) this browser's hint
  const signedIn = usePrefsSignedIn();
  useEffect(() => {
    if (signedIn) apply?.(acct);
  }, [apply, acct, signedIn]);
  return null;
}

export function useTheme(): ThemeCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error('useTheme outside ThemeProvider');
  return c;
}
