// [1.11 stage D] Exchange management cmdlets: a risk accepted on a sensor (api.md § [1.11 stage D]
// "Exchange management cmdlets: a risk accepted on a sensor"). In 1.10 option B needed the area
// toggle, the global cmdlets toggle and the organisation's opt-in; now it is one decision on the
// device's PowerShell collection sensor. The card is asked for only on such a sensor's page
// (`collector.status` / `psrp`) and shows only when the server says it `applies`.
//  - Accept: a warning dialog that names the risk and asks for an explicit "I accept the risk"
//    tick; the body carries `confirm: "accept_risk"` (422 confirm_required otherwise).
//  - Withdraw: a confirmation; the cmdlet sensors then read "Management cmdlets are off".
//  - 422 risk_not_applicable: the sensor is not (any more) the PowerShell collection sensor of a
//    device with an Exchange organisation link: said, nothing changes.
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../../api/client';
import { isPsrpCollectionSensor, qkStageD, stageDApi } from '../../../api/fewerToggles';
import { useAuth } from '../../../hooks/auth';
import { formatDateTime } from '../../../lib/format';
import { HelpTip } from '../../HelpTip';
import { Banner } from '../../kit';
import { Button, Card, Checkbox, ErrorBox, Modal, Notice } from '../../ui';

export function RiskAcceptanceCard({
  sensor,
}: {
  sensor: { id: number; device_id: number; config?: unknown };
}) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const asks = isPsrpCollectionSensor(sensor.config);
  const q = useQuery({
    queryKey: qkStageD.risk(sensor.id),
    queryFn: () => stageDApi.risk(sensor.id),
    enabled: asks,
    retry: false,
  });
  const [dialog, setDialog] = useState<'accept' | 'withdraw' | null>(null);
  const [sure, setSure] = useState(false);
  const set = useMutation({
    mutationFn: (accepted: boolean) => stageDApi.setRisk(sensor.id, accepted),
    onSuccess: (r) => {
      qc.setQueryData(qkStageD.risk(sensor.id), r);
      void qc.invalidateQueries({ queryKey: qkStageD.sections(sensor.device_id) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      setDialog(null);
      setSure(false);
    },
  });
  if (!asks || !q.data?.applies) return null;
  const r = q.data;
  const close = () => {
    setDialog(null);
    setSure(false);
    set.reset();
  };
  const notApplicable = isApiError(set.error) && set.error.code === 'risk_not_applicable';
  const acceptId = `risk-accept-${sensor.id}`;
  return (
    <Card title={t('risk.title')}>
      <div
        className="grid gap-3 text-[14px]"
        data-testid="risk-acceptance"
        data-accepted={r.accepted}
      >
        <p className="m-0 text-ink-muted">{t('risk.what')}</p>
        {r.accepted ? (
          <Banner tone="down" title={t('risk.acceptedTitle')}>
            <span data-testid="risk-accepted">
              {r.origin === 'upgrade'
                ? t('risk.byUpgrade')
                : t('risk.by', {
                    user: r.accepted_by ?? '—',
                    time: r.accepted_at ? formatDateTime(r.accepted_at) : '—',
                  })}
            </span>
          </Banner>
        ) : (
          <p className="m-0" data-testid="risk-off">
            <span aria-hidden="true">○ </span>
            {t('risk.off')}
          </p>
        )}
        {isAdmin && (
          <div className="flex flex-wrap items-center gap-2">
            {r.accepted ? (
              <Button size="sm" onClick={() => setDialog('withdraw')} data-testid="risk-withdraw">
                {t('risk.withdraw')}
              </Button>
            ) : (
              <span className="inline-flex items-center gap-1">
                <Button
                  size="sm"
                  variant="danger"
                  id={acceptId}
                  onClick={() => setDialog('accept')}
                  data-testid="risk-accept"
                >
                  {t('risk.accept')}
                </Button>
                <HelpTip helpKey="help.sensor.riskAccept" fieldId={acceptId} />
              </span>
            )}
          </div>
        )}
        <ErrorBox error={q.error} />
      </div>
      {dialog === 'accept' && (
        <Modal
          open
          title={t('risk.acceptTitle')}
          onClose={close}
          testId="risk-accept-dialog"
          footer={
            <>
              <Button onClick={close}>{t('common.cancel')}</Button>
              <Button
                variant="danger"
                disabled={!sure || notApplicable}
                busy={set.isPending}
                onClick={() => set.mutate(true)}
                data-testid="risk-accept-do"
              >
                {t('risk.acceptDo')}
              </Button>
            </>
          }
        >
          <div className="grid gap-3 text-[14px]">
            <Notice tone="warning">
              <span className="grid gap-1" data-testid="risk-warning">
                <b>{t('risk.warnTitle')}</b>
                <span>{t('risk.warnBody')}</span>
              </span>
            </Notice>
            <p className="m-0 text-ink-muted">{t('risk.warnStill')}</p>
            <Checkbox label={t('risk.acceptCheck')} checked={sure} onChange={setSure} />
            {notApplicable ? (
              <Notice tone="warning">
                <span data-testid="risk-not-applicable">{t('errors.risk_not_applicable')}</span>
              </Notice>
            ) : (
              <ErrorBox error={set.error} />
            )}
          </div>
        </Modal>
      )}
      {dialog === 'withdraw' && (
        <Modal
          open
          title={t('risk.withdrawTitle')}
          onClose={close}
          testId="risk-withdraw-dialog"
          footer={
            <>
              <Button onClick={close}>{t('common.cancel')}</Button>
              <Button
                variant="danger"
                busy={set.isPending}
                onClick={() => set.mutate(false)}
                data-testid="risk-withdraw-do"
              >
                {t('risk.withdrawDo')}
              </Button>
            </>
          }
        >
          <p className="m-0 text-[14px]">{t('risk.withdrawBody')}</p>
          <ErrorBox error={set.error} />
        </Modal>
      )}
    </Card>
  );
}
