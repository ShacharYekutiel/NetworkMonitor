// Test helpers for the infra cards (Vitest only; never imported by the app).
//
// The cards render at once from their own queries, but every admin control (check / accept /
// withdraw, confirm, settings links, …) is behind `isAdmin`, which is false until the session is
// known: `/api/setup/status`, then `/api/auth/me`. In the app nothing renders before that
// (AppRoutes shows Loading while auth is `loading`); in a test, DashWrap renders the card next to a
// still-loading AuthProvider. A test that reads an admin control right after some other element
// appeared therefore races the two auth requests (2026-12-06, docs/dev/infra-team.md "Open test
// issues"). Render `<AuthResolved />` inside the AuthProvider and `await waitForAuth(role)` before
// reading an admin control, or before asserting a viewer's missing controls (so that "absent"
// means "viewer", not "not loaded yet").
import { screen } from '@testing-library/react';
import { expect } from 'vitest';
import { useAuth } from '../../hooks/auth';

/** Rendered once the session is known, with the user's role. */
export function AuthResolved() {
  const { state, user } = useAuth();
  return state === 'authenticated' ? (
    <span data-testid="auth-resolved" data-role={user?.role} hidden />
  ) : null;
}

/** Waits until the session is known; with `role`, asserts it. */
export async function waitForAuth(role?: 'admin' | 'viewer'): Promise<void> {
  const el = await screen.findByTestId('auth-resolved');
  if (role) expect(el).toHaveAttribute('data-role', role);
}
