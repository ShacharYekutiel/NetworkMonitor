import { createContext, useContext } from 'react';
import type { MenuTab } from '../../lib/menu';

/** What pages may ask of the premium shell (e.g. the home's "All screens" row). */
export type Shell = {
  openMenu: (tab?: MenuTab) => void;
  /** closes the unpinned menu sheet (a pinned menu stays), e.g. when a dialog opens from its tree */
  closeMenu: () => void;
};
export const ShellContext = createContext<Shell>({
  openMenu: () => undefined,
  closeMenu: () => undefined,
});
export const useShell = (): Shell => useContext(ShellContext);

/**
 * [1.6.0] Before the unpinned sheet `menuId` closes (it becomes inert): if focus is inside it, move
 * focus to the ☰ button that controls it. A dialog opened from the sheet's tree then returns focus to
 * that button when it closes, not to a tree item that can no longer take focus (which left focus on
 * <body>). Returns whether focus moved.
 */
export function focusMenuButton(menuId: string, doc: Document = document): boolean {
  const sheet = doc.getElementById(menuId);
  const active = doc.activeElement;
  if (!sheet || !active || !sheet.contains(active)) return false;
  const button = doc.querySelector<HTMLElement>(`button[aria-controls="${menuId}"]`);
  if (!button) return false;
  button.focus();
  return doc.activeElement === button;
}
