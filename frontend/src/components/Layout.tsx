import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Outlet, useLocation, useNavigationType } from 'react-router';
import { RouteErrorBoundary } from './AppErrorBoundary';
import { useTranslation } from 'react-i18next';
import { DOCK_MIN_WIDTH, useMinWidth } from '../hooks/media';
import { useSensorTypes } from '../hooks/queries';
import { useAllValuesClaim } from '../hooks/useDashboardData';
import { declaresOwnValues } from '../lib/dashLive';
import { useAccountPref } from '../hooks/prefs';
import { legacyMenuTab, legacyPinned, writeMenuTab, writePinned, type MenuTab } from '../lib/menu';
import { asBool, asEnum } from '../lib/prefs';
import { GlobalMaintenanceBanner } from './Maintenance';
import { LoadBanner } from './infra/LoadBanner';
import { MenuPanel } from './shell/MenuPanel';
import { OperationToasts } from './operations/OperationToasts';
import { FAB_CLEARANCE, ReportButton } from './shell/ReportButton';
import { focusMenuButton, ShellContext } from './shell/shellContext';
import { TopBar } from './shell/TopBar';
import { TreeMenuProvider } from './treemenu/TreeContextMenu';
import { UpdateBanner } from './shell/UpdateBanner';
import { cx } from './ui';

export { Mark } from './shell/TopBar';

/** Pages that show the device tree context (the menu opens on the Inventory there by default). */
export function isTreePage(pathname: string): boolean {
  return (
    pathname === '/' ||
    pathname.startsWith('/groups/') ||
    pathname.startsWith('/devices/') ||
    pathname.startsWith('/sensors/')
  );
}

const MENU_ID = 'nm-menu';
const asMenuTab = asEnum<MenuTab>(['screens', 'inventory']);

function reducedMotion(): boolean {
  return !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Premium shell (docs/design-system/premium/BUILD.md § 3.2): a translucent top bar over the page,
 * the ☰ menu as a sheet (or docked when pinned), and a push transition between pages.
 */
export function Layout() {
  const { i18n } = useTranslation();
  useSensorTypes(); // [1.3.1] named value maps for enum value texts everywhere
  const location = useLocation();
  const navType = useNavigationType();
  // [prefs] docked / sheet and the tab follow the account
  const [pinnedPref, setPinnedState] = useAccountPref('menu.pinned', false, {
    normalize: asBool,
    legacy: { read: () => legacyPinned(), write: (p) => writePinned(p) },
  });
  // [1.7.0] below the tablet breakpoint the menu is always the drawer: a docked menu would leave
  // the page a narrow strip. The preference itself is kept (and applies again on a wide screen).
  const canDock = useMinWidth(DOCK_MIN_WIDTH);
  const pinned = pinnedPref && canDock;
  const pinnedRef = useRef(pinned);
  pinnedRef.current = pinned;
  const [open, setOpen] = useState(false);
  // [dash-D1] value interest on the shared socket (architecture § IT.2.4): every page but a
  // dashboard view, and the tree while it is visible, render values they did not declare
  useAllValuesClaim(!declaresOwnValues(location.pathname) || pinned || open);
  const [tabPref, setTabPref] = useAccountPref<MenuTab>('menu.tab', 'screens', {
    normalize: asMenuTab,
    legacy: { read: () => legacyMenuTab(), write: (t) => writeMenuTab(t) },
  });
  // [prefs] A shortcut that opens the menu at a tab (home "Devices", "All screens") shows that tab
  // for this opening only: it is navigation, not a choice. Only picking a tab in the menu itself
  // is saved to the account.
  const [shownTab, setShownTab] = useState<MenuTab | null>(null);
  const tab = shownTab ?? tabPref;

  const setPinned = useCallback(
    (p: boolean) => {
      pinnedRef.current = p;
      setPinnedState(p);
      if (!p) setOpen(false);
    },
    [setPinnedState],
  );
  const setTab = useCallback(
    (t: MenuTab) => {
      setShownTab(null);
      setTabPref(t);
    },
    [setTabPref],
  );
  const close = useCallback(() => setOpen(false), []);
  // the sheet closed (page change, ☰, outside click): the next opening shows the saved tab again
  useEffect(() => {
    if (!open && !pinned) setShownTab(null);
  }, [open, pinned]);

  const shell = useMemo(
    () => ({
      openMenu: (t?: MenuTab) => {
        if (t) setShownTab(t);
        if (!pinnedRef.current) setOpen(true);
      },
      closeMenu: () => {
        // a pinned menu stays (and keeps its focus); the sheet hands focus to the ☰ button first
        if (pinnedRef.current) return;
        focusMenuButton(MENU_ID);
        close();
      },
    }),
    [close],
  );

  // A page change closes the sheet (a pinned menu stays).
  useEffect(() => setOpen(false), [location.pathname]);

  // The ☰ button opens/closes the sheet; pressed while the menu is locked it unlocks (§ 6b).
  const onMenu = () => {
    if (pinned) return setPinned(false);
    setOpen((o) => !o);
  };

  // Push transition: slide 30px + fade (forward from the inline end, back from the start).
  const pageRef = useRef<HTMLDivElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const first = useRef(true);
  useLayoutEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    mainRef.current?.scrollTo?.({ top: 0 });
    const el = pageRef.current;
    if (!el || reducedMotion() || typeof el.animate !== 'function') return;
    const rtl = i18n.dir() === 'rtl';
    const back = navType === 'POP';
    const dx = (back ? -30 : 30) * (rtl ? -1 : 1);
    el.animate(
      [
        { opacity: 0, transform: `translateX(${dx}px)` },
        { opacity: 1, transform: 'none' },
      ],
      { duration: 420, easing: 'cubic-bezier(.32,.72,0,1)' },
    );
    // Only the path counts as a new page (tabs and filters live in the query string).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  return (
    <ShellContext.Provider value={shell}>
      {/* the group / device / sensor context menu on every screen (tree, rows, cards, nodes) */}
      <TreeMenuProvider>
        <div className="relative flex h-screen overflow-hidden print:block print:h-auto print:overflow-visible">
          {pinned && (
            <MenuPanel
              id={MENU_ID}
              pinned
              open
              tab={tab}
              onTab={setTab}
              onPin={setPinned}
              canPin={canDock}
              onClose={close}
            />
          )}
          <main
            ref={mainRef}
            className="relative min-w-0 flex-1 overflow-y-auto pt-header [container-type:inline-size] print:overflow-visible print:pt-0"
          >
            <div className="print:hidden">
              <GlobalMaintenanceBanner />
            </div>
            {/* [infra-F0] F0-F3 banner slot: monitoring load (admins, while an infra area is ON) */}
            <div className="px-4 print:hidden sm:px-6">
              <LoadBanner />
            </div>
            {/* [1.10.0] owner item 8: "Version X is available" (admins, while the check is ON) */}
            <div className="px-4 print:hidden sm:px-6">
              <UpdateBanner />
            </div>
            <div
              ref={pageRef}
              className={cx(
                // [net-next] the bottom safe area keeps the last actions clear of the report button
                FAB_CLEARANCE,
                'pt-2 print:max-w-none print:p-0',
                // pinned: the column fills the space next to the menu with 36px gutters (§ 6b)
                pinned ? 'px-9' : 'mx-auto max-w-page px-6',
              )}
            >
              <RouteErrorBoundary>
                <Outlet />
              </RouteErrorBoundary>
            </div>
          </main>
          <TopBar menuId={MENU_ID} menuOpen={open || pinned} onMenu={onMenu} />
          {/* [1.8.1] report a bug / request a feature (under the menu sheet, drawers, toasts) */}
          <ReportButton />
          {/* [ops] completion toasts of my operations (renders nothing itself) */}
          <OperationToasts />
          {!pinned && (
            <>
              <div
                aria-hidden="true"
                onClick={close}
                className={cx(
                  'fixed inset-0 z-50 bg-overlay backdrop-blur-[4px] transition-opacity duration-300 print:hidden',
                  open ? 'opacity-100' : 'pointer-events-none opacity-0',
                )}
              />
              {/* Remounted when the direction changes: the closed sheet's end side flips from right
                  to left, and a kept element would animate its off-screen transform across the
                  page (and an open started meanwhile would slide in from the wrong side). */}
              <MenuPanel
                key={i18n.dir()}
                id={MENU_ID}
                pinned={false}
                open={open}
                tab={tab}
                onTab={setTab}
                onPin={setPinned}
                canPin={canDock}
                onClose={close}
              />
            </>
          )}
        </div>
      </TreeMenuProvider>
    </ShellContext.Provider>
  );
}
