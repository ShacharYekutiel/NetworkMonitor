// [1.8.0] Download a table of an assistant answer as a file: Excel (.xlsx) or CSV, the user's
// choice. "Full data" tables are rebuilt by the server from the system's data
// (GET /api/assistant/tables/{message}/{seq}); "as shown" tables hold the cells shown in the
// chat (GET /api/assistant/messages/{id}/tables/{index}). The browser downloads with its
// session (no public link); errors (data turned off, gone) show as a toast.
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { parseError } from '../../api/client';
import {
  dispositionFilename,
  EXPORT_FORMATS,
  type ExportFormat,
  shownTableHref,
  tableExportHref,
} from '../../lib/assistant';
import { DownloadIcon } from '../icons';
import { ExportButton } from '../operations/ExportButton';
import { useToast } from '../toast';
import { cx } from '../ui';

const STORE_KEY = 'nm.assistant.exportFormat';

function storedFormat(): ExportFormat {
  try {
    const v = window.localStorage.getItem(STORE_KEY);
    return v === 'csv' ? 'csv' : 'xlsx';
  } catch {
    return 'xlsx';
  }
}

function storeFormat(f: ExportFormat): void {
  try {
    window.localStorage.setItem(STORE_KEY, f);
  } catch {
    /* private mode: the choice is not remembered */
  }
}

export type TableSource =
  { kind: 'data'; ref: string } | { kind: 'shown'; messageId: number; index: number };

const REF = /^table\/(\d{1,19})\/(\d{1,10})$/;

/** The input of the `export.assistant_table` kind (api.md § [ops] Starting). */
export function backgroundParams(src: TableSource, format: ExportFormat): Record<string, unknown> {
  if (src.kind === 'shown')
    return { source: 'shown', message_id: src.messageId, index: src.index, format };
  const m = REF.exec(src.ref);
  return { source: 'data', message_id: Number(m?.[1]), seq: Number(m?.[2]), format };
}

export function exportHref(src: TableSource, format: ExportFormat): string | null {
  return src.kind === 'data'
    ? tableExportHref(src.ref, format)
    : shownTableHref(src.messageId, src.index, format);
}

/** Save a fetched file (blob) under the server's file name. */
async function saveResponse(res: Response, fallback: string): Promise<void> {
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = dispositionFilename(res.headers.get('Content-Disposition'), fallback);
  a.rel = 'noopener';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

export function TableDownload({
  source,
  defaultFormat,
  card,
}: {
  source: TableSource;
  /** the format the assistant was asked for (export_table); else the user's last choice */
  defaultFormat?: ExportFormat;
  /** the larger card of an export_table step (else a compact bar under a table) */
  card?: boolean;
}) {
  const { t } = useTranslation();
  const toast = useToast();
  const [format, setFormat] = useState<ExportFormat>(() => defaultFormat ?? storedFormat());
  const [busy, setBusy] = useState(false);
  const href = exportHref(source, format);
  if (!href) return null;
  const choose = (f: ExportFormat) => {
    setFormat(f);
    storeFormat(f);
  };
  const download = async () => {
    setBusy(true);
    try {
      const res = await fetch(href, { credentials: 'same-origin' });
      if (!res.ok) {
        const err = await parseError(res);
        toast.push(
          'error',
          t(`assistant.export.error.${err.code}`, {
            defaultValue: t('assistant.export.failed', { message: err.message }),
          }),
        );
        return;
      }
      await saveResponse(res, `netmon-table.${format}`);
      if (res.headers.get('X-Netmon-Truncated') === 'true')
        toast.push('info', t('assistant.export.capped'));
    } catch {
      toast.push('error', t('assistant.export.failed', { message: '' }));
    } finally {
      setBusy(false);
    }
  };
  const kindText =
    source.kind === 'data' ? t('assistant.export.fullData') : t('assistant.export.asShown');
  return (
    <span
      role="group"
      aria-label={t('assistant.export.group')}
      data-testid="table-download"
      data-kind={source.kind}
      className={cx(
        'inline-flex max-w-full flex-wrap items-center gap-x-2 gap-y-1.5 text-[13px] leading-5',
        card
          ? 'rounded-[14px] bg-chip px-3.5 py-2.5'
          : 'my-1 rounded-[12px] border border-border bg-surface px-2.5 py-1.5',
      )}
    >
      <DownloadIcon size={15} className="shrink-0 text-ink-muted" />
      <span className="text-ink-muted" data-testid="table-download-kind">
        {card ? t('assistant.export.cardTitle') : kindText}
      </span>
      <span
        role="radiogroup"
        aria-label={t('assistant.export.format')}
        className="inline-flex rounded-full bg-chip p-0.5"
      >
        {EXPORT_FORMATS.map((f) => (
          <button
            key={f}
            type="button"
            role="radio"
            aria-checked={format === f}
            data-format={f}
            onClick={() => choose(f)}
            className={cx(
              'rounded-full px-2.5 py-0.5 text-[12.5px] font-medium transition-colors',
              format === f
                ? 'bg-surface text-ink shadow-[0_1px_2px_rgba(0,0,0,0.12)]'
                : 'text-ink-muted hover:text-ink',
            )}
          >
            {t(`assistant.export.fmt.${f}`)}
          </button>
        ))}
      </span>
      {/* [ops] "Download now" (unchanged) or "Prepare in the background" (link in My operations) */}
      <ExportButton
        kind="export.assistant_table"
        params={backgroundParams(source, format)}
        directHref={href}
        onDirect={() => void download()}
        directBusy={busy}
        label={t('assistant.export.download')}
        icon={false}
        size="sm"
        variant="primary"
        testId="table-export"
        estimate={source.kind === 'shown'}
        mainTestId="table-download-link"
      />
      {/* [1.8.1] say plainly what the file holds: a data table is rebuilt from the system's
          data, so it can have more rows than the summary shown in the answer */}
      <span className="basis-full text-[12px] text-ink-subtle" data-testid="table-download-note">
        {source.kind === 'data' ? t('assistant.export.dataNote') : t('assistant.export.shownNote')}
      </span>
    </span>
  );
}
