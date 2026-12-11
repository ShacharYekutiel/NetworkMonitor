// [1.10.0] Owner item 8: "Version X is available" for admins (api.md § [update-check]). Shown only
// while the check is ON and found a newer release this admin has not dismissed; the dismissal is per
// version and lives in the account preferences (`update.dismissed`), so a later release shows again.
// No update and no download: a link to the release notes only. Nothing for viewers, nothing while OFF
// (no request either: the admin's user object carries `update_check: true` only while ON).
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { qkUpdateCheck, updateCheckApi, type UpdateCheckStatus } from '../../api/updateCheck';
import { useAuth } from '../../hooks/auth';
import { useAccountPref } from '../../hooks/prefs';
import { ShieldIcon, XIcon } from '../icons';
import { cx } from '../ui';

const asVersion = (v: unknown): string | undefined =>
  typeof v === 'string' && /^\d{1,6}\.\d{1,6}\.\d{1,6}$/.test(v) ? v : undefined;

/** Whether the banner shows for this answer and this dismissal. */
export function updateBannerShown(s: UpdateCheckStatus | undefined, dismissed: string): boolean {
  const v = s?.latest?.version;
  return !!s && s.enabled && s.update_available && !!v && v !== dismissed;
}

export function UpdateBanner() {
  const { isAdmin, user } = useAuth();
  // asked only while the check is ON (the hint on the admin's own user object): while OFF the shell
  // makes no request for it at all
  const on = isAdmin && user?.update_check === true;
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const [dismissed, setDismissed] = useAccountPref<string>('update.dismissed', '', {
    normalize: asVersion,
  });
  const q = useQuery({
    queryKey: qkUpdateCheck,
    queryFn: updateCheckApi.get,
    enabled: on,
    retry: false,
    refetchInterval: 6 * 3600_000,
    refetchOnWindowFocus: false,
  });
  const s = q.data;
  if (!on || !updateBannerShown(s, dismissed) || !s?.latest?.version) return null;
  const latest = s.latest;
  const version = latest.version ?? '';
  return (
    <div
      role="status"
      data-testid="update-banner"
      className={cx(
        'mx-auto mt-2 max-w-page rounded-lg px-4 py-3 text-[14px] text-ink',
        latest.security ? 'bg-status-warning-soft' : 'bg-accent-soft',
      )}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="font-semibold">{t('updateBanner.title', { version })}</span>
        {latest.security && (
          <span
            className="inline-flex items-center gap-1 text-status-warning"
            data-testid="update-banner-security"
          >
            <ShieldIcon size={14} />
            {t('updateBanner.security')}
          </span>
        )}
        <span className="text-ink-muted">
          {t('updateBanner.current', { version: s.current_version })}
        </span>
        {latest.notes && (
          <button
            type="button"
            className="text-[13px] font-medium text-accent-ink hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
            aria-expanded={open}
            aria-controls="update-banner-notes"
            onClick={() => setOpen((o) => !o)}
          >
            {open ? t('updateBanner.hideChanges') : t('updateBanner.showChanges')}
          </button>
        )}
        {latest.url && (
          <a
            href={latest.url}
            target="_blank"
            rel="noopener noreferrer"
            className="text-[13px] font-medium text-accent-ink hover:underline"
            data-testid="update-banner-link"
          >
            {t('updateBanner.notes')}
          </a>
        )}
        <button
          type="button"
          className="ms-auto inline-flex items-center gap-1 rounded text-[13px] text-ink-muted hover:text-ink focus-visible:outline focus-visible:outline-2 focus-visible:outline-focus"
          onClick={() => setDismissed(version)}
          data-testid="update-banner-dismiss"
        >
          <XIcon size={14} />
          {t('updateBanner.dismiss')}
        </button>
      </div>
      {open && latest.notes && (
        <div id="update-banner-notes" className="mt-2">
          {/* plain text, never HTML: the release notes come from outside */}
          <p className="m-0 max-h-64 overflow-y-auto whitespace-pre-wrap break-words text-[13.5px] text-ink-muted">
            {latest.notes}
            {latest.notes_truncated ? '…' : ''}
          </p>
        </div>
      )}
    </div>
  );
}
