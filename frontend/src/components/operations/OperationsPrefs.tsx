// [ops] The "My operations" section of the account page (architecture § 18.8 "Account"): the
// completion toasts, the own-screen toast, the export buttons' preselected choice and [ops-sched]
// the scheduled runs. Account preferences ([prefs]), never browser storage.
import { useTranslation } from 'react-i18next';
import {
  useExportsModePref,
  useOperationsScheduledPref,
  useOperationsToastOwnScreenPref,
  useOperationsToastPref,
} from '../../hooks/operations';
import { EXPORTS_MODES, TOAST_PREFS } from '../../lib/operations';
import { Card, SegmentedControl, Switch } from '../ui';

export function OperationsPrefsCard() {
  const { t } = useTranslation();
  const [toast, setToast] = useOperationsToastPref();
  const [own, setOwn] = useOperationsToastOwnScreenPref();
  const [mode, setMode] = useExportsModePref();
  const [scheduled, setScheduled] = useOperationsScheduledPref();
  return (
    <Card title={t('operations.prefs.title')}>
      <div className="grid gap-5" data-testid="account-operations">
        <p className="m-0 text-[14px] text-ink-muted">{t('operations.prefs.intro')}</p>
        <div className="grid gap-1.5">
          <span className="text-[13.5px] text-ink-muted">{t('operations.prefs.toast')}</span>
          <SegmentedControl
            label={t('operations.prefs.toast')}
            value={toast}
            onChange={setToast}
            className="justify-self-start"
            options={TOAST_PREFS.map((v) => ({
              value: v,
              label: t(`operations.prefs.toastValue.${v}`),
            }))}
          />
        </div>
        <div className="flex items-center justify-between gap-4">
          <div className="grid min-w-0 gap-0.5">
            <span className="text-[14px] text-ink">{t('operations.prefs.ownScreen')}</span>
            <span className="text-xs text-ink-subtle">{t('operations.prefs.ownScreenHint')}</span>
          </div>
          <Switch
            checked={own}
            onChange={setOwn}
            label={t('operations.prefs.ownScreen')}
            disabled={toast === 'off'}
          />
        </div>
        <div className="grid gap-1.5">
          <span className="text-[13.5px] text-ink-muted">{t('operations.prefs.exports')}</span>
          <SegmentedControl
            label={t('operations.prefs.exports')}
            value={mode}
            onChange={setMode}
            className="justify-self-start"
            options={EXPORTS_MODES.map((v) => ({
              value: v,
              label: t(`operations.prefs.exportsValue.${v}`),
            }))}
          />
          <span className="text-xs text-ink-subtle">{t('operations.prefs.exportsHint')}</span>
        </div>
        {/* [ops-sched] */}
        <div
          className="flex items-center justify-between gap-4"
          data-testid="account-ops-scheduled"
        >
          <div className="grid min-w-0 gap-0.5">
            <span className="text-[14px] text-ink">{t('operations.prefs.scheduled')}</span>
            <span className="text-xs text-ink-subtle">{t('operations.prefs.scheduledHint')}</span>
          </div>
          <Switch
            checked={scheduled}
            onChange={setScheduled}
            label={t('operations.prefs.scheduled')}
          />
        </div>
      </div>
    </Card>
  );
}
