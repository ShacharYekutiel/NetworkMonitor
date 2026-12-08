// [dash-D1] `text` widget: Markdown rendered as text only (architecture § IT.2.7); the kiosk gets
// plain text without links.
import { useMemo } from 'react';
import type { DashWidget } from '../../../api/dashboards';
import { dashMarkdownText, renderDashMarkdown } from '../../../lib/dashMarkdown';

export function TextWidget({ widget, kiosk }: { widget: DashWidget; kiosk?: boolean }) {
  const src = typeof widget.options.markdown === 'string' ? widget.options.markdown : '';
  const html = useMemo(() => (kiosk ? '' : renderDashMarkdown(src)), [src, kiosk]);
  if (kiosk)
    return (
      <div
        dir="auto"
        data-testid="text-widget"
        className="whitespace-pre-line text-[15px] text-ink"
      >
        {dashMarkdownText(src)}
      </div>
    );
  return (
    <div
      data-testid="text-widget"
      className="nm-md text-[15px] text-ink"
      // safe: markdown-it with html disabled escapes the source (lib/dashMarkdown.ts)
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
