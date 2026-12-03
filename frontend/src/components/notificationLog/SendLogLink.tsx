// [notif-log] Small pieces of the send log used outside its section: a channel's last result (the
// channel list) and the link to the filtered log (sensor / device pages; admins only, like the log).
import { Link } from 'react-router';
import { useTranslation } from 'react-i18next';
import type { NotificationChannel } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { formatDateTime, formatShortTime } from '../../lib/format';
import { bidiTime } from '../../lib/grouping';
import { logLink } from '../../lib/notificationLog';
import { SendIcon } from '../icons';

/** The channel's latest send: when it last worked, or (newer) when it last failed, in red. */
export function ChannelLastResult({ channel: c }: { channel: NotificationChannel }) {
  const { t } = useTranslation();
  const failed =
    !!c.last_failed_at &&
    (!c.last_sent_at || Date.parse(c.last_failed_at) >= Date.parse(c.last_sent_at));
  if (failed)
    return (
      <span
        className="block text-status-down"
        title={c.last_error ? `${formatDateTime(c.last_failed_at)}: ${c.last_error}` : undefined}
        data-testid="channel-last-failed"
      >
        {t('sendLog.lastFailed', { time: bidiTime(formatShortTime(c.last_failed_at)) })}
        {c.last_error && <span className="sr-only">: {c.last_error}</span>}
      </span>
    );
  if (c.last_sent_at)
    return (
      <span
        className="block"
        title={formatDateTime(c.last_sent_at)}
        data-testid="channel-last-sent"
      >
        {t('sendLog.lastSent', { time: bidiTime(formatShortTime(c.last_sent_at)) })}
      </span>
    );
  return null;
}

/** "Send log" link to the notifications page, filtered to one device or sensor (admins). */
export function SendLogLink({
  device,
  sensor,
  name,
  className,
}: {
  device?: number;
  sensor?: number;
  name: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  if (!isAdmin) return null;
  return (
    <Link
      to={logLink({ device, sensor })}
      title={t('sendLog.linkTitle', { name })}
      data-testid="send-log-link"
      className={
        className ??
        'inline-flex h-8 items-center gap-1.5 whitespace-nowrap rounded-full bg-chip px-3 text-[13px] font-medium text-ink-muted no-underline hover:text-ink'
      }
    >
      <SendIcon size={14} />
      {t('sendLog.link')}
    </Link>
  );
}
