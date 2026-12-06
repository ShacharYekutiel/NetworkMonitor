// An error boundary around one settings card / section: a render error inside it shows a contained
// message (en / he) with a retry, and the rest of the page stays usable. Before it, a crash in any card
// unmounted the whole app (owner defect on release-infra bef8545: a blank page until a reload).
import { Component, type ErrorInfo, type ReactNode } from 'react';
import { useInfraT } from '../i18n/infra';
import { Button } from './ui';

function Fallback({ error, onRetry }: { error: Error; onRetry: () => void }) {
  const ti = useInfraT();
  return (
    <div
      role="alert"
      data-testid="section-error"
      className="m-4 grid gap-2 rounded-lg bg-status-down-soft px-4 py-3 text-[14px] text-ink"
    >
      <p className="m-0 font-semibold">{ti('boundary.title')}</p>
      <p className="m-0 text-ink-muted">{ti('boundary.body')}</p>
      <p className="m-0 break-words font-mono text-xs text-ink-muted" dir="ltr">
        {error.name}: {error.message}
      </p>
      <div>
        <Button size="sm" onClick={onRetry} data-testid="section-error-retry">
          {ti('boundary.retry')}
        </Button>
      </div>
    </div>
  );
}

export class SectionBoundary extends Component<
  {
    children: ReactNode;
    /** a short name in the console log (which card failed) */
    name: string;
    /** a change (e.g. the selected tab) clears a shown error */
    resetKey?: unknown;
  },
  { error: Error | null; key: unknown }
> {
  state: { error: Error | null; key: unknown } = { error: null, key: this.props.resetKey };

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  static getDerivedStateFromProps(
    props: { resetKey?: unknown },
    state: { error: Error | null; key: unknown },
  ) {
    return props.resetKey === state.key ? null : { error: null, key: props.resetKey };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(`[SectionBoundary] ${this.props.name}:`, error, info.componentStack);
  }

  render() {
    if (this.state.error)
      return <Fallback error={this.state.error} onRetry={() => this.setState({ error: null })} />;
    return this.props.children;
  }
}
