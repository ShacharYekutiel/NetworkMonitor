// [dash-D1] D1-F11: widgets also render on the NOC wall screen (/noc), which has no session, no
// AuthProvider and no ThemeProvider. These read the context when it is there and fall back to the
// kiosk's answer (no admin; always dark) when it is not.
import { useAuth } from '../../hooks/auth';
import { useTheme } from '../../hooks/theme';

export function useIsAdminOrFalse(): boolean {
  try {
    return useAuth().isAdmin;
  } catch {
    return false;
  }
}

export function useDarkOrTrue(): boolean {
  try {
    return useTheme().dark;
  } catch {
    return true;
  }
}
