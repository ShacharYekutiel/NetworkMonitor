// The app's top-level error boundaries: a render error anywhere shows a readable panel (en / he, the
// error's name and message, a reload button) instead of a blank page. Before them, any uncaught render
// error unmounted the whole React tree (owner reports on release-infra bef8545: Settings › Features and
// the template-bind dialog both left a white page until a refresh).
//
// The texts are inline on purpose: this panel must render even when the cause is the i18n resources
// themselves (a chunk or namespace that failed to load), so it reads only `document.documentElement`'s
// lang / i18n's current language and never calls `t()`. Only the error's name and message are shown
// (no stack, no component stack, no request data); the full error goes to the console.
import { Component, type ErrorInfo, type ReactNode } from 'react';
import { useLocation } from 'react-router';
import i18n from '../i18n';

const TEXT = {
  en: {
    title: 'Something went wrong on this page',
    body: 'An error stopped this page from being shown. Reloading usually fixes it; if it repeats, please report the text below.',
    reload: 'Reload the page',
    retry: 'Try again',
  },
  he: {
    title: 'משהו השתבש בדף הזה',
    body: 'שגיאה מנעה את הצגת הדף. טעינה מחדש בדרך כלל פותרת זאת; אם זה חוזר, דווחו על הטקסט שלמטה.',
    reload: 'טעינת הדף מחדש',
    retry: 'נסו שוב',
  },
} as const;

function lang(): 'en' | 'he' {
  let l: string;
  try {
    l = i18n.language || document.documentElement.lang || '';
  } catch {
    l = '';
  }
  return l.startsWith('he') ? 'he' : 'en';
}

export function ErrorPanel({ error, onRetry }: { error: Error; onRetry?: () => void }) {
  const l = lang();
  const tx = TEXT[l];
  return (
    <div
      role="alert"
      data-testid="app-error"
      dir={l === 'he' ? 'rtl' : 'ltr'}
      lang={l}
      className="mx-auto my-10 grid max-w-2xl gap-3 rounded-xl bg-status-down-soft px-6 py-5 text-[15px] text-ink"
    >
      <h1 className="m-0 text-[19px] font-semibold">{tx.title}</h1>
      <p className="m-0 text-ink-muted">{tx.body}</p>
      <p
        className="m-0 break-words font-mono text-xs text-ink-muted"
        dir="ltr"
        data-testid="app-error-message"
      >
        {error.name}: {error.message}
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="rounded-lg bg-accent px-4 py-2 font-medium text-white"
          onClick={() => window.location.reload()}
          data-testid="app-error-reload"
        >
          {tx.reload}
        </button>
        {onRetry && (
          <button
            type="button"
            className="rounded-lg bg-chip px-4 py-2 font-medium text-ink"
            onClick={onRetry}
            data-testid="app-error-retry"
          >
            {tx.retry}
          </button>
        )}
      </div>
    </div>
  );
}

type Props = { children: ReactNode; name: string; resetKey?: unknown };
type State = { error: Error | null; key: unknown };

export class AppErrorBoundary extends Component<Props, State> {
  state: State = { error: null, key: this.props.resetKey };

  static getDerivedStateFromError(error: unknown): Partial<State> {
    return { error: error instanceof Error ? error : new Error(String(error)) };
  }

  static getDerivedStateFromProps(props: Props, state: State): Partial<State> | null {
    return props.resetKey === state.key ? null : { error: null, key: props.resetKey };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error(`[AppErrorBoundary] ${this.props.name}:`, error, info.componentStack);
  }

  render() {
    if (this.state.error)
      return <ErrorPanel error={this.state.error} onRetry={() => this.setState({ error: null })} />;
    return this.props.children;
  }
}

/**
 * Around the routed page inside the shell: the menu and top bar stay usable, and navigating to
 * another page (a new location) clears the error.
 */
export function RouteErrorBoundary({ children }: { children: ReactNode }) {
  const { pathname, search } = useLocation();
  return (
    <AppErrorBoundary name="route" resetKey={pathname + search}>
      {children}
    </AppErrorBoundary>
  );
}
