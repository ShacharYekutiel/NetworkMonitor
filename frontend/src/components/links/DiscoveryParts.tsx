// [1.11 stage C] Shared parts of the discovery-rule UI (DiscoveryRules, RuleDialog): the rule's name,
// errors with the server's localised text first, one line for a sync result, and a preview.
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import {
  countOf,
  type L10n,
  type Rule,
  type SyncAnswer,
  type SyncResult,
} from '../../api/discoveryRules';
import { l10n } from '../../lib/templates';
import { errorMessage } from '../../lib/errors';
import { ErrorBox, Notice, cx } from '../ui';

export const ruleName = (n: L10n | string, lang: string) =>
  typeof n === 'string' ? n : l10n(n, lang);

/** ErrorBox with the server's localised text first. */
export function RuleErrorBox({ error, className }: { error: unknown; className?: string }) {
  const { i18n } = useTranslation();
  return (
    <ErrorBox
      error={error}
      className={className}
      format={(t, e) => {
        if (isApiError(e)) {
          const l = (e.details?.[0] as { message_l10n?: unknown } | undefined)?.message_l10n;
          if (l && typeof l === 'object') {
            const v = (l as Record<string, unknown>)[i18n.language.startsWith('he') ? 'he' : 'en'];
            if (typeof v === 'string' && v) return v;
          }
        }
        return errorMessage(t, e);
      }}
    />
  );
}

/** One line for a sync result (the rule's `last_result`, or a run / turn-on answer). */
export function ResultLine({
  kind,
  result,
  className,
}: {
  kind: Rule['kind'];
  result: SyncResult | SyncAnswer | null | undefined;
  className?: string;
}) {
  const { t } = useTranslation();
  if (!result) return null;
  if (result.queued === true)
    return (
      <span className={cx('text-[13px] text-ink-muted', className)} data-testid="rule-result">
        {t('links.disc.result.queued')}
      </span>
    );
  if (result.error)
    return (
      <span className={cx('text-[13px] text-status-warning', className)} data-testid="rule-result">
        {result.error === 'no_answer'
          ? t('links.disc.result.noAnswer')
          : t('links.disc.result.error', { error: result.error })}
      </span>
    );
  if (result.baseline === true)
    return (
      <span className={cx('text-[13px] text-ink-muted', className)} data-testid="rule-result">
        {t('links.disc.result.baseline', { count: countOf(result.present) })}
      </span>
    );
  return (
    <span
      className={cx('text-[13px] text-ink-muted', className)}
      data-testid="rule-result"
      data-kind={kind}
    >
      {t('links.disc.result.summary', {
        added: countOf(result.added),
        missing: countOf(result.missing),
        back: countOf(result.back),
      })}
      {countOf(result.capped) > 0 && (
        <> · {t('links.disc.result.capped', { count: countOf(result.capped) })}</>
      )}
      {countOf(result.moved) > 0 && (
        <span data-testid="rule-result-moved">
          {' · '}
          {t('links.disc.result.moved', { count: countOf(result.moved) })}
        </span>
      )}
      {countOf(result.removed) > 0 && (
        <span data-testid="rule-result-removed">
          {' · '}
          {t('links.disc.result.removed', { count: countOf(result.removed) })}
        </span>
      )}
    </span>
  );
}

/** The lists of a run / turn-on answer: interfaces renumbered (same sensor) and objects removed. */
export function ResultDetails({ result }: { result: SyncAnswer | null | undefined }) {
  const { t } = useTranslation();
  if (!result || result.error) return null;
  const moved = Array.isArray(result.moved) ? result.moved : [];
  const removed = Array.isArray(result.removed) ? result.removed : [];
  if (!moved.length && !removed.length) return null;
  return (
    <div className="grid gap-1 text-[13px]" data-testid="rule-result-details">
      {moved.length > 0 && (
        <div data-testid="rule-moved">
          <div className="font-medium">{t('links.disc.result.moved', { count: moved.length })}</div>
          <ul className="m-0 mt-0.5 list-disc ps-5">
            {moved.map((m) => (
              <li key={m.sensor_id}>
                <bdi dir="auto">{m.name}</bdi>{' '}
                <span className="text-ink-muted">
                  {t('links.disc.result.movedFromTo', { from: keyText(m.from), to: keyText(m.to) })}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {removed.length > 0 && (
        <div data-testid="rule-removed">
          <div className="font-medium">
            {t('links.disc.result.removed', { count: removed.length })}
          </div>
          <ul className="m-0 mt-0.5 list-disc ps-5">
            {removed.map((r, i) => (
              <li key={r.sensor_id ?? `k${i}`}>
                <bdi dir="auto">{r.name}</bdi>
              </li>
            ))}
          </ul>
          <p className="m-0 text-xs text-ink-muted">{t('links.disc.result.historyKept')}</p>
        </div>
      )}
    </div>
  );
}

/** An object's key / an ifIndex as text (numbers and lists as written by the server). */
export function keyText(k: unknown): string {
  if (typeof k === 'string') return k;
  if (typeof k === 'number') return String(k);
  return JSON.stringify(k);
}

/** What a preview says the next sync would do. */
export function PreviewView({ kind, p }: { kind: Rule['kind']; p: SyncAnswer }) {
  const { t } = useTranslation();
  if (p.error)
    return (
      <Notice tone="warning">
        <span data-testid="rule-preview-error">{t('links.disc.result.noAnswer')}</span>
      </Notice>
    );
  const news = Array.isArray(p.new) ? p.new : [];
  const missing = Array.isArray(p.missing) ? p.missing : [];
  const partial =
    (p.failed_entries?.length ?? 0) > 0 ||
    (p.partial_entries?.length ?? 0) > 0 ||
    (p.truncated_tables?.length ?? 0) > 0;
  return (
    <div className="grid gap-2 text-[13.5px]" data-testid="rule-preview">
      {kind === 'snmp_interfaces' && p.first === true && (
        <Notice tone="info">
          <span data-testid="rule-preview-baseline">{t('links.disc.preview.baseline')}</span>
        </Notice>
      )}
      <p className="m-0">{t('links.disc.preview.present', { count: countOf(p.present) })}</p>
      {news.length > 0 ? (
        <div>
          <div className="font-medium">
            {t('links.disc.preview.willAdd', { count: news.length })}
          </div>
          <ul className="m-0 mt-1 list-disc ps-5">
            {news.map((r, i) => (
              <li key={i}>
                <bdi dir="auto">{r.name}</bdi>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <p className="m-0 text-ink-muted">{t('links.disc.preview.nothingNew')}</p>
      )}
      {countOf(p.capped) > 0 && (
        <p className="m-0 text-xs text-ink-muted">
          {t('links.disc.result.capped', { count: countOf(p.capped) })}
        </p>
      )}
      {missing.length > 0 && (
        <div>
          <div className="font-medium">
            {t('links.disc.preview.willPause', { count: missing.length })}
          </div>
          <ul className="m-0 mt-1 list-disc ps-5">
            {missing.map((s) => (
              <li key={s.sensor_id}>
                <bdi dir="auto">{s.name ?? `#${s.sensor_id}`}</bdi>
              </li>
            ))}
          </ul>
        </div>
      )}
      {countOf(p.back) > 0 && (
        <p className="m-0">{t('links.disc.preview.back', { count: countOf(p.back) })}</p>
      )}
      {countOf(p.moved) > 0 && (
        <p className="m-0" data-testid="rule-preview-moved">
          {t('links.disc.preview.moved', { count: countOf(p.moved) })}
        </p>
      )}
      {countOf(p.due_for_removal) > 0 && (
        <div data-testid="rule-preview-removal">
          <div className="font-medium text-status-warning">
            {t('links.disc.preview.willRemove', { count: countOf(p.due_for_removal) })}
          </div>
          {Array.isArray(p.due_for_removal) && (
            <ul className="m-0 mt-1 list-disc ps-5">
              {p.due_for_removal.map((r, i) => (
                <li key={r.sensor_id ?? `k${i}`}>
                  <bdi dir="auto">{r.name ?? keyText(r.key)}</bdi>
                </li>
              ))}
            </ul>
          )}
          <p className="m-0 text-xs text-ink-muted">{t('links.disc.result.historyKept')}</p>
        </div>
      )}
      {partial && (
        <p className="m-0 text-xs text-status-warning">{t('links.disc.preview.partial')}</p>
      )}
    </div>
  );
}
