// [dash-D1] The section wrapper of the home lists (moved unchanged from pages/Dashboard.tsx).
import type { ReactNode } from 'react';

export function Section({ children, id }: { children: ReactNode; id?: string }) {
  return (
    <section id={id} className="min-w-0 scroll-mt-24">
      {children}
    </section>
  );
}
