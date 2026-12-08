import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { asEnum, LEGACY_THEME_KEY, THEME_HINT_KEY } from '../lib/prefs';
import { useAccountPref, usePrefsSignedIn } from './prefs';

export type ThemeChoice = 'system' | 'light' | 'dark';
/**
 * [prefs] The theme follows the account (`theme` preference). This browser keeps the last
 * known value only as a render hint (THEME_HINT_KEY), so the first paint has the right colours;
 * the account value wins once signed in. [1.7.0] The hint is never adopted into an account (only
 * the pre-upgrade value under THEME_KEY is, once per browser) and is removed at logout.
 */
export const THEME_KEY = LEGACY_THEME_KEY;
export { THEME_HINT_KEY };
export const THEME_CHOICES = ['system', 'light', 'dark'] as const;
const asTheme = asEnum<ThemeChoice>(THEME_CHOICES);

type ThemeCtx = {
  choice: ThemeChoice;
  dark: boolean;
  setChoice: (c: ThemeChoice) => void;
  /** @internal ThemeAccountSync: apply the account value / route changes to the account */
  bind?: (persist: ((c: ThemeChoice) => void) | null) => void;
  apply?: (c: ThemeChoice) => void;
  /** @internal signed out: show this theme without remembering it */
  show?: (c: ThemeChoice) => void;
};
const Ctx = createContext<ThemeCtx | null>(null);

/** The paint hint (the last theme shown in this browser while signed in). */
export function readThemeHint(): ThemeChoice | undefined {
  try {
    return asTheme(localStorage.getItem(THEME_HINT_KEY));
  } catch {
    return undefined;
  }
}

/** The theme a release before account preferences stored (adoption only). */
export function readLegacyTheme(): ThemeChoice | undefined {
  try {
    return asTheme(localStorage.getItem(THEME_KEY));
  } catch {
    return undefined;
  }
}

function writeThemeHint(c: ThemeChoice): void {
  try {
    localStorage.setItem(THEME_HINT_KEY, c);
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
  const [choice, setChoiceState] = useState<ThemeChoice>(
    () => readThemeHint() ?? readLegacyTheme() ?? 'system',
  );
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
  // before paint: a frame with the previous theme's class must never show (e.g. after sign-out)
  useLayoutEffect(() => {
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
      show: setChoiceState,
    }),
    [choice, dark, apply],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

/**
 * [dash-D1] D1-F11: the NOC wall screen is always dark and has no account to save a theme to:
 * a fixed theme for the components it shares with the app (the kiosk page sets the dark tokens
 * on its own root with data-theme; this changes nothing on the document).
 */
const KIOSK_THEME: ThemeCtx = Object.freeze({
  choice: 'dark',
  dark: true,
  setChoice: () => undefined,
});
export function KioskThemeProvider({ children }: { children: ReactNode }) {
  return <Ctx.Provider value={KIOSK_THEME}>{children}</Ctx.Provider>;
}

/**
 * [prefs] Inside the auth / preferences providers: shows the account's theme once signed in
 * (an account without one adopts this browser's old choice once) and saves a change to it.
 */
export function ThemeAccountSync() {
  const theme = useContext(Ctx);
  const [acct, setAcct] = useAccountPref<ThemeChoice>('theme', 'system', {
    normalize: asTheme,
    legacy: { read: readLegacyTheme },
  });
  const bind = theme?.bind;
  const apply = theme?.apply;
  const show = theme?.show;
  useEffect(() => {
    bind?.(setAcct);
    return () => bind?.(null);
  }, [bind, setAcct]);
  // signed out the provider already shows (and keeps) this browser's hint
  const signedIn = usePrefsSignedIn();
  useEffect(() => {
    if (signedIn) apply?.(acct);
  }, [apply, acct, signedIn]);
  // [1.7.0] signed out after a session (logout, expiry): the login page shows the system theme,
  // not the previous account's (the browser's cached copy is cleared by the auth provider)
  const wasSignedIn = useRef(false);
  useEffect(() => {
    if (signedIn) wasSignedIn.current = true;
    else if (wasSignedIn.current) {
      wasSignedIn.current = false;
      show?.('system');
    }
  }, [signedIn, show]);
  return null;
}

/**
 * [1.7.0] For the auth provider: back to the system theme, called in the same state update as
 * the sign-out, so no render after it (the login page) shows the previous account's theme.
 * A no-op outside the ThemeProvider.
 */
export function useResetTheme(): () => void {
  const show = useContext(Ctx)?.show;
  return useCallback(() => show?.('system'), [show]);
}

export function useTheme(): ThemeCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error('useTheme outside ThemeProvider');
  return c;
}
