// [ops] Export split button (architecture § 18.8 "Exports", api.md § [ops] Exports).
// The main part does the preselected choice (account preference `exports.mode`); the menu always
// offers both: "Download now" (the unchanged direct endpoint) and "Prepare in the background"
// (POST /api/operations, the file is then in My operations). Before offering "Download now" the
// estimate says whether the direct file would hold everything; when it would not, "Download now"
// is disabled with the reason and the main part prepares the file in the background.
import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useNavigate } from 'react-router';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import {
  newRequestId,
  opsApi,
  type ExportEstimate,
  type ExportKind,
  type Operation,
} from '../../api/operations';
import { useExportsModePref, useStartOperation } from '../../hooks/operations';
import type { ExportsMode } from '../../lib/operations';
import { errorMessage } from '../../lib/errors';
import { ChevronDownIcon, DownloadIcon } from '../icons';
import { useToast } from '../toast';
import { buttonClass, cx, Spinner } from '../ui';

export type ExportMode = ExportsMode;

/** Can "Download now" be offered? Unknown sizes (rows null, no estimate) keep it offered. */
export function directAllowed(e: ExportEstimate | undefined): boolean {
  return !e || e.rows === null || e.direct;
}

/** The text of a `409 export_space` refusal: which limit, with the numbers (visible degradation). */
export function exportSpaceText(t: TFunction, e: unknown): string | null {
  if (!isApiError(e) || e.code !== 'export_space') return null;
  const d = (e.details?.[0] ?? {}) as Record<string, unknown>;
  const n = (x: unknown) => (typeof x === 'number' ? x.toLocaleString() : '?');
  return d.limit === 'min_free_mb'
    ? t('exports.space.minFree', { free: n(d.free_mb), limit: n(d.limit_mb) })
    : t('exports.space.maxTotal', { used: n(d.used_mb), limit: n(d.limit_mb) });
}

export function ExportButton({
  kind,
  params,
  label,
  directHref,
  onDirect,
  directBusy,
  estimate = true,
  size = 'md',
  variant = 'secondary',
  testId,
  mainTestId,
  icon = true,
  unit,
}: {
  kind: ExportKind;
  /** the kind's input (api.md § Starting), also sent to the estimate */
  params: Record<string, unknown>;
  /** the visible name of the export ("Export CSV") */
  label: ReactNode;
  /** the direct download URL (an <a download>) … */
  directHref?: string;
  /** … or a handler that downloads it (the assistant tables fetch and save) */
  onDirect?: () => void;
  directBusy?: boolean;
  /** ask the server how big the export is (off for exports without a direct limit) */
  estimate?: boolean;
  size?: 'sm' | 'md';
  variant?: 'secondary' | 'primary';
  testId?: string;
  /** test id of the main part (default `<testId>-main`) */
  mainTestId?: string;
  icon?: boolean;
  /** what the estimate counts ("rows" / "devices") */
  unit?: 'rows' | 'devices';
}) {
  const { t, i18n } = useTranslation();
  const toast = useToast();
  const navigate = useNavigate();
  const [mode, setMode] = useExportsModePref();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const est = useQuery({
    queryKey: ['operations', 'estimate', kind, params],
    queryFn: () => opsApi.estimate(kind, params),
    enabled: estimate,
    staleTime: 30_000,
    retry: false,
  });
  const allowed = directAllowed(est.data);
  const effective: ExportMode = mode === 'direct' && allowed ? 'direct' : 'background';
  const fmt = (n: number) => n.toLocaleString(i18n.language);
  const tooBig =
    !allowed && est.data && est.data.rows !== null && est.data.direct_max !== null
      ? t(`exports.tooBig.${unit ?? (kind === 'export.config_zip' ? 'devices' : 'rows')}`, {
          rows: fmt(est.data.rows),
          max: fmt(est.data.direct_max),
        })
      : null;

  // one request_id per click (a retry of the same click would reuse it; a new click is new work)
  const starter = useStartOperation();
  const startExport = () =>
    starter.mutate(
      { kind, request_id: newRequestId(), params },
      {
        onSuccess: (r: { operation: Operation }) => {
          const name = r.operation.file?.name ?? r.operation.target?.name ?? '';
          toast.push('info', name ? t('exports.started', { name }) : t('exports.startedNoName'), {
            label: t('exports.show'),
            onClick: () => navigate(`/operations/${r.operation.id}`),
          });
        },
        onError: (e) => toast.push('error', exportSpaceText(t, e) ?? errorMessage(t, e)),
      },
    );

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setOpen(false);
        ref.current?.querySelector<HTMLButtonElement>('[data-caret]')?.focus();
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    // focus the first enabled item
    ref.current?.querySelector<HTMLButtonElement>('[role="menuitemradio"]:not(:disabled)')?.focus();
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  const directRef = useRef<HTMLAnchorElement>(null);
  const runDirect = () => {
    if (onDirect) onDirect();
    else directRef.current?.click();
  };
  const choose = (m: ExportMode) => {
    setOpen(false);
    setMode(m);
    if (m === 'direct') runDirect();
    else startExport();
  };
  const onMenuKey = (e: React.KeyboardEvent) => {
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const items = [
      ...(ref.current?.querySelectorAll<HTMLButtonElement>(
        '[role="menuitemradio"]:not(:disabled)',
      ) ?? []),
    ];
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    const next = items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length];
    next?.focus();
  };

  const main = cx(buttonClass(variant, size), 'rounded-e-none');
  const busy = starter.isPending || (effective === 'direct' && !!directBusy);
  return (
    <div
      ref={ref}
      className="relative inline-flex"
      data-testid={testId}
      data-mode={effective}
      role="group"
      aria-label={typeof label === 'string' ? label : undefined}
    >
      {/* hidden anchor of the direct download, so both the main part and the menu can use it */}
      {directHref && !onDirect && (
        <a ref={directRef} href={directHref} download hidden tabIndex={-1} aria-hidden="true" />
      )}
      {effective === 'direct' && directHref ? (
        <a
          className={main}
          href={directHref}
          download
          data-testid={mainTestId ?? (testId && `${testId}-main`)}
          title={t('exports.directTitle')}
          aria-busy={directBusy || undefined}
          onClick={
            onDirect
              ? (e) => {
                  if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return;
                  e.preventDefault();
                  if (!directBusy) onDirect();
                }
              : undefined
          }
        >
          {directBusy ? <Spinner className="h-3.5 w-3.5" /> : icon && <DownloadIcon size={15} />}
          {label}
        </a>
      ) : (
        <button
          type="button"
          className={main}
          disabled={busy}
          onClick={() => (effective === 'direct' ? runDirect() : startExport())}
          data-testid={mainTestId ?? (testId && `${testId}-main`)}
          title={effective === 'direct' ? t('exports.directTitle') : t('exports.backgroundTitle')}
        >
          {busy ? <Spinner className="h-3.5 w-3.5" /> : icon && <DownloadIcon size={15} />}
          {label}
          {effective === 'background' && (
            <span className="text-ink-muted">· {t('exports.inBackgroundShort')}</span>
          )}
        </button>
      )}
      <button
        type="button"
        data-caret
        className={cx(buttonClass(variant, size), 'rounded-s-none border-s border-line !px-2')}
        aria-label={t('exports.choose')}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen((o) => !o)}
        data-testid={testId && `${testId}-menu`}
      >
        <ChevronDownIcon size={14} />
      </button>
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={t('exports.choose')}
          onKeyDown={onMenuKey}
          className="absolute end-0 top-full z-40 mt-2 grid w-[min(340px,calc(100vw-32px))] gap-1 rounded-[16px] bg-surface p-2 text-sm text-ink shadow-[0_18px_60px_rgba(0,0,0,0.18),0_0_0_1px_var(--border)]"
        >
          <button
            type="button"
            role="menuitemradio"
            aria-checked={effective === 'direct'}
            disabled={!allowed || (!directHref && !onDirect)}
            onClick={() => choose('direct')}
            className="grid gap-0.5 rounded-[10px] px-3 py-2 text-start hover:bg-chip focus:bg-chip focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
            data-testid={testId && `${testId}-direct`}
          >
            <span className="font-medium">
              {effective === 'direct' && <span aria-hidden="true">✓ </span>}
              {t('exports.direct')}
            </span>
            <span className="text-xs text-ink-muted">{tooBig ?? t('exports.directHint')}</span>
          </button>
          <button
            type="button"
            role="menuitemradio"
            aria-checked={effective === 'background'}
            onClick={() => choose('background')}
            className="grid gap-0.5 rounded-[10px] px-3 py-2 text-start hover:bg-chip focus:bg-chip focus:outline-none"
            data-testid={testId && `${testId}-background`}
          >
            <span className="font-medium">
              {effective === 'background' && <span aria-hidden="true">✓ </span>}
              {t('exports.background')}
            </span>
            <span className="text-xs text-ink-muted">{t('exports.backgroundHint')}</span>
          </button>
          <p className="m-0 px-3 pb-1 pt-0.5 text-[11.5px] text-ink-subtle">
            {t('exports.remembered')}
          </p>
        </div>
      )}
      {tooBig && (
        <span className="sr-only" data-testid={testId && `${testId}-toobig`}>
          {tooBig}
        </span>
      )}
    </div>
  );
}
