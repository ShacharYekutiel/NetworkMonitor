// [1.7.0] Where the login page sends a user who just signed in.

/** Pages for admins only (the router's AdminOnly routes, router.tsx): a viewer lands on "/". */
const ADMIN_ONLY_PREFIXES = [
  '/assistant',
  '/incidents',
  '/audit',
  '/discovery',
  '/notifications',
  '/settings',
  '/users',
];

export function isAdminOnlyPath(path: string): boolean {
  const p = path.split(/[?#]/)[0];
  return ADMIN_ONLY_PREFIXES.some((x) => p === x || p.startsWith(`${x}/`));
}

/** Where the login page sends a user who just signed in. */
export function landingPath(from: string | undefined, role: string): string {
  if (!from || from === '/login' || !from.startsWith('/')) return '/';
  return role !== 'admin' && isAdminOnlyPath(from) ? '/' : from;
}
