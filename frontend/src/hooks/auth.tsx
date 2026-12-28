import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { setUnauthorizedHandler, isApiError } from '../api/client';
import { endpoints } from '../api/endpoints';
import type { Language, User } from '../api/types';
import { setLanguage, storedLanguage } from '../i18n';
import { clearSignedInCache } from '../lib/prefs';
import { writeSkip } from '../lib/sso';
import { PrefsProvider } from './prefs';
import { ThemeAccountSync, useResetTheme } from './theme';

export type BootState = 'loading' | 'setup' | 'anonymous' | 'authenticated' | 'error';

type AuthCtx = {
  state: BootState;
  user: User | null;
  isAdmin: boolean;
  bootError: unknown;
  /** Called after login / setup succeeds. */
  signedIn: (user: User) => void;
  setUser: (user: User) => void;
  /** [1.4.1] `everywhere`: also end the user's sessions in other browsers */
  logout: (everywhere?: boolean, revokeApiTokens?: boolean) => Promise<void>;
  /** Session expired or was revoked. */
  expire: () => void;
  /**
   * [1.7.0] Signed out by the user (logout): the login page must not send the next account
   * back to the page the previous one was on (it may not even have access to it).
   */
  loggedOut: boolean;
  setupRequired: () => void;
  retry: () => void;
};

const Ctx = createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<BootState>('loading');
  const [user, setUserState] = useState<User | null>(null);
  const [bootError, setBootError] = useState<unknown>(null);
  const [bootKey, setBootKey] = useState(0);
  const [loggedOut, setLoggedOut] = useState(false);
  const resetTheme = useResetTheme();

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const st = await endpoints.setupStatus();
        if (cancelled) return;
        if (st.setup_required) {
          await applyPreLoginLanguage();
          if (!cancelled) setState('setup');
          return;
        }
        try {
          const me = await endpoints.me();
          if (cancelled) return;
          setUserState(me.user);
          setLanguage(me.user.language);
          setState('authenticated');
        } catch (e) {
          if (isApiError(e) && e.status === 401) {
            await applyPreLoginLanguage();
            if (!cancelled) setState('anonymous');
          } else if (isApiError(e) && e.code === 'setup_required') {
            if (!cancelled) setState('setup');
          } else throw e;
        }
      } catch (e) {
        if (!cancelled) {
          setBootError(e);
          setState('error');
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [bootKey]);

  const expire = useCallback(() => {
    // [1.7.0] what this browser cached for the account (the theme paint hint) goes with it
    clearSignedInCache();
    // the previous account's theme goes in the same update as the account (no render shows it)
    resetTheme();
    setUserState(null);
    qc.clear();
    setState((s) => (s === 'setup' ? s : 'anonymous'));
  }, [qc, resetTheme]);

  useEffect(() => {
    setUnauthorizedHandler(() => expire());
    return () => setUnauthorizedHandler(null);
  }, [expire]);

  const keepPrefs = useCallback(
    (u: User) =>
      setUserState((prev) =>
        u.preferences === undefined && prev?.id === u.id
          ? // [1.10.0] a users-API object carries neither: keep the own user's update-check hint
            prev.update_check === undefined
            ? { ...u, preferences: prev.preferences }
            : { ...u, preferences: prev.preferences, update_check: prev.update_check }
          : u,
      ),
    [],
  );

  const signedIn = useCallback((u: User) => {
    setLoggedOut(false);
    setUserState(u);
    setLanguage(u.language);
    setState('authenticated');
  }, []);

  const logout = useCallback(
    async (everywhere = false, revokeApiTokens = true) => {
      // [3] the login page must not sign in again automatically (Kerberos) after a logout
      writeSkip(typeof sessionStorage === 'undefined' ? null : sessionStorage, true);
      try {
        await endpoints.logout(everywhere, revokeApiTokens);
      } catch {
        /* ignore */
      }
      setLoggedOut(true);
      expire();
    },
    [expire],
  );

  const value = useMemo<AuthCtx>(
    () => ({
      state,
      user,
      isAdmin: user?.role === 'admin',
      bootError,
      signedIn,
      // [prefs] a User from the users API carries no preferences: keep the account's
      setUser: keepPrefs,
      logout,
      expire,
      loggedOut,
      setupRequired: () => setState('setup'),
      retry: () => {
        setState('loading');
        setBootKey((k) => k + 1);
      },
    }),
    [state, user, bootError, signedIn, keepPrefs, logout, expire, loggedOut],
  );
  return (
    <Ctx.Provider value={value}>
      {/* [prefs] the account's UI preferences (and the theme that follows them) */}
      <PrefsProvider user={user} setUser={setUserState}>
        <ThemeAccountSync />
        {children}
      </PrefsProvider>
    </Ctx.Provider>
  );
}

const noop = () => undefined;

/**
 * [dash-D1] D1-F11: the NOC wall screen (/noc) has no session. It authenticates with its own
 * screen token (kiosk view / kiosk WS), never with a session, so the blocks and widgets it shares
 * with the app read this fixed, read-only answer instead of `AuthProvider`'s: nobody is signed
 * in, not an admin, and every session action is a no-op (no boot requests, no logout call, no 401
 * handler). Entry points shown only to admins or signed-in users therefore stay hidden.
 */
const KIOSK_AUTH: AuthCtx = Object.freeze({
  state: 'anonymous',
  user: null,
  isAdmin: false,
  bootError: null,
  signedIn: noop,
  setUser: noop,
  logout: async () => undefined,
  expire: noop,
  loggedOut: false,
  setupRequired: noop,
  retry: noop,
});

/** The read-only auth context of the wall screen (see KIOSK_AUTH). */
export function KioskAuthProvider({ children }: { children: ReactNode }) {
  return <Ctx.Provider value={KIOSK_AUTH}>{children}</Ctx.Provider>;
}

async function applyPreLoginLanguage(): Promise<void> {
  const stored = storedLanguage();
  if (stored) {
    setLanguage(stored, false);
    return;
  }
  try {
    const pub = await endpoints.publicSettings();
    setLanguage(pub.default_language as Language, false);
  } catch {
    /* keep current */
  }
}

/** [1.10.0] The auth context, or null outside an AuthProvider (forms mounted alone in tests). */
export function useAuthOptional(): AuthCtx | null {
  return useContext(Ctx);
}

export function useAuth(): AuthCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error('useAuth outside AuthProvider');
  return c;
}
