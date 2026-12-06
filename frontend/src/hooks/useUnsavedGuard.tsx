// [dash-D1] D1-F9: leaving with unsaved changes asks first (architecture § IT.2.3). The app uses
// BrowserRouter, so there is no `useBlocker`; instead, while `dirty`:
// (1) `beforeunload` (tab close, reload, a typed address);
// (2) a capture-phase click listener on the document stops same-origin links (router <Link>s render
//     one) — not modified clicks, `target="_blank"`, `download` or hash-only links — and asks; "Leave"
//     navigates;
// (3) Back / Forward: one sentinel history entry with the same address is pushed; a `popstate`
//     re-pushes it and asks; "Leave" goes back past it. The sentinel is removed (history.back(),
//     only while it is the current entry) when the changes are saved or dropped and on unmount;
// (4) navigations by code inside the editor go through the returned `leave(to)`, which disarms
//     the guard and removes the sentinel first.
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router';
import { ConfirmDialog } from '../components/ui';
import { useInfraT } from '../i18n/infra';

const MARK = '__nmUnsaved';
let seq = 0;

type Ask = { kind: 'link'; href: string } | { kind: 'pop' };

/** Whether a click on `a` is a plain same-origin navigation the guard must stop. */
export function isGuardedClick(
  e: MouseEvent,
  a: HTMLAnchorElement,
  loc: Location = window.location,
): boolean {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)
    return false;
  if (a.target && a.target !== '_self') return false;
  if (a.hasAttribute('download')) return false;
  const href = a.getAttribute('href');
  if (!href) return false;
  let url: URL;
  try {
    url = new URL(href, loc.href);
  } catch {
    return false;
  }
  if (url.origin !== loc.origin) return false;
  // a hash-only link stays on the page
  if (url.pathname === loc.pathname && url.search === loc.search && url.hash) return false;
  return true;
}

export function useUnsavedGuard(dirty: boolean) {
  const ti = useInfraT();
  const navigate = useNavigate();
  const [ask, setAsk] = useState<Ask | null>(null);
  const armed = useRef(false);
  armed.current = dirty;
  const id = useRef(0);
  const sentinel = useRef(false);
  const ignorePops = useRef(0);

  const onSentinel = () =>
    sentinel.current &&
    (window.history.state as Record<string, unknown> | null)?.[MARK] === id.current;

  const pushSentinel = useCallback(() => {
    id.current = ++seq;
    window.history.pushState(
      { ...(window.history.state ?? {}), [MARK]: id.current },
      '',
      window.location.href,
    );
    sentinel.current = true;
  }, []);

  /** Removes the sentinel when it is the current entry, then runs `then`. */
  const dropSentinel = useCallback((then?: () => void) => {
    if (!onSentinel()) {
      sentinel.current = false;
      then?.();
      return;
    }
    sentinel.current = false;
    ignorePops.current += 1;
    const done = () => {
      window.removeEventListener('popstate', done);
      then?.();
    };
    window.addEventListener('popstate', done);
    window.history.back();
  }, []);

  // (3) the sentinel follows `dirty`
  useEffect(() => {
    if (dirty && !sentinel.current) pushSentinel();
    else if (!dirty && sentinel.current) dropSentinel();
  }, [dirty, pushSentinel, dropSentinel]);
  useEffect(() => () => dropSentinel(), [dropSentinel]);

  useEffect(() => {
    const onPop = () => {
      if (ignorePops.current > 0) {
        ignorePops.current -= 1;
        return;
      }
      if (!armed.current) return;
      // Back / Forward left the sentinel: put it back and ask
      sentinel.current = false;
      pushSentinel();
      setAsk({ kind: 'pop' });
    };
    // (1)
    const onUnload = (e: BeforeUnloadEvent) => {
      if (!armed.current) return;
      e.preventDefault();
      e.returnValue = '';
    };
    // (2)
    const onClick = (e: MouseEvent) => {
      if (!armed.current) return;
      const a = (e.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
      if (!a || !isGuardedClick(e, a)) return;
      e.preventDefault();
      e.stopPropagation();
      const u = new URL(a.getAttribute('href')!, window.location.href);
      setAsk({ kind: 'link', href: u.pathname + u.search + u.hash });
    };
    window.addEventListener('popstate', onPop);
    window.addEventListener('beforeunload', onUnload);
    document.addEventListener('click', onClick, true);
    return () => {
      window.removeEventListener('popstate', onPop);
      window.removeEventListener('beforeunload', onUnload);
      document.removeEventListener('click', onClick, true);
    };
  }, [pushSentinel]);

  /** (4) A navigation by code: disarm, drop the sentinel, then go. */
  const leave = useCallback(
    (to: string) => {
      armed.current = false;
      dropSentinel(() => navigate(to));
    },
    [dropSentinel, navigate],
  );

  const confirmLeave = () => {
    const a = ask;
    setAsk(null);
    armed.current = false;
    if (a?.kind === 'link') leave(a.href);
    else if (a?.kind === 'pop') {
      // the sentinel was re-pushed: go back past it and the editor's own entry
      sentinel.current = false;
      ignorePops.current += 1;
      window.history.go(onSentinelNow() ? -2 : -1);
    }
  };
  const onSentinelNow = () =>
    (window.history.state as Record<string, unknown> | null)?.[MARK] === id.current;

  const dialog = (
    <ConfirmDialog
      open={!!ask}
      title={ti('dash.ed.leaveTitle')}
      message={ti('dash.ed.leave')}
      confirmLabel={ti('dash.ed.leaveConfirm')}
      onConfirm={confirmLeave}
      onClose={() => setAsk(null)}
    />
  );
  return { dialog, leave, asking: !!ask };
}
