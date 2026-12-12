// [help] Mounting a settings form with the (i) help ON, for the coverage tests (expectEveryFieldHasHelp).
import type { ReactNode } from 'react';
import { render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router';
import { qk } from '../api/endpoints';
import type { Settings } from '../api/types';
import { ToastProvider } from '../components/toast';
import { HelpOn } from './help';
import { mockFetch, type Call } from './v13';

/** Renders `ui` inside router, query client (settings seeded), toasts and the help ON. */
export function mountWithHelp(
  ui: ReactNode,
  opts: { settings?: Settings; data?: [readonly unknown[], unknown][]; path?: string } = {},
): { container: HTMLElement; calls: Call[]; qc: QueryClient } {
  const calls = mockFetch(() => ({ status: 200, body: {} }));
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  if (opts.settings) qc.setQueryData(qk.settings, opts.settings);
  for (const [k, v] of opts.data ?? []) qc.setQueryData(k, v);
  const { container } = render(
    <MemoryRouter initialEntries={[opts.path ?? '/']}>
      <QueryClientProvider client={qc}>
        <ToastProvider>
          <HelpOn>{ui}</HelpOn>
        </ToastProvider>
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { container, calls, qc };
}
