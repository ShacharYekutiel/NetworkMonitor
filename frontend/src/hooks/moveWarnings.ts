// [infra-S7] NL-V 5: `useMoveWarnings()` returns a function a move's success handler calls with the
// response; when it carries warnings, one non-blocking notice (an `info` toast, plain text: the
// shared toast takes a string) names the devices (lib/moveWarnings.ts). No warnings, or a response
// without the key: nothing. Follow-up (lead): with the shared toast's 1.8.1 `ToastAction`, add
// "Open device" → `navigate(`/devices/${moveWarningTarget(ws)}`)` (useNavigate: callers are routed).
import { useCallback } from 'react';
import { useToast } from '../components/toast';
import { useInfraT } from '../i18n/infra';
import { moveWarningsOf, moveWarningsTotal, moveWarningText } from '../lib/moveWarnings';

export function useMoveWarnings(): (response: unknown) => void {
  const ti = useInfraT();
  const toast = useToast();
  return useCallback(
    (response: unknown) => {
      // a move response, or a finished tree.move / discovery.import operation ([ops])
      const ws = moveWarningsOf(response);
      const text = moveWarningText(ti, ws, moveWarningsTotal(response, ws.length));
      if (text) toast.push('info', text);
    },
    [ti, toast],
  );
}
