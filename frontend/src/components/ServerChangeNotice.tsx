import { useTranslation } from 'react-i18next';
import type { ServerForm } from '../hooks/serverForm';
import { Button, Notice } from './ui';

/**
 * [1.9] Shown inside a settings form whose server copy changed while the user was editing it
 * (`useServerForm`): the user's values are kept; "Load the change" drops them.
 */
export function ServerChangeNotice({
  form,
  className,
}: {
  form: Pick<ServerForm<unknown>, 'conflict' | 'load'>;
  className?: string;
}) {
  const { t } = useTranslation();
  if (!form.conflict) return null;
  return (
    <div role="status" data-testid="server-change-notice" className={className}>
      <Notice tone="warning" className="text-sm">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <p className="font-medium">{t('serverForm.changed')}</p>
            <p className="mt-0.5 text-ink-muted">{t('serverForm.kept')}</p>
          </div>
          <Button size="sm" onClick={form.load} title={t('serverForm.loadHint')}>
            {t('serverForm.load')}
          </Button>
        </div>
      </Notice>
    </div>
  );
}
