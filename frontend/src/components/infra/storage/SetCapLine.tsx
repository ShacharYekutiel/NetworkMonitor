// [infra-S2] One capped set (api.md § [infra-S2] `SetCap`, c26d694): which limit applied, the
// numbers, and what to raise. `set_max`: only sensors are limited — the set's own limit (admins:
// "Change the list's limit…" when the set is stored, `set_id`), then the ceiling setting
// `infra_set_max_instances`; `query_rows`: the list itself is incomplete — the setting
// `infra_query_max_rows`. Settings are linked for admins (Settings › Features › limits).
import { useState } from 'react';
import { Link } from 'react-router';
import { useMutation } from '@tanstack/react-query';
import { infraSetApi, type SetCap } from '../../../api/infraStorage';
import { useInfraT } from '../../../i18n/infra';
import { formatNumber } from '../../../lib/format';
import { StatusGlyph } from '../../Status';
import { Button, ErrorBox, Field, Input, Modal } from '../../ui';
import { storageSetName } from './setName';
import { limitAnchor } from '../settings/InfraLimits';

function SetMaxDialog({
  cap,
  onClose,
  onDone,
}: {
  cap: SetCap;
  onClose: () => void;
  onDone: () => void;
}) {
  const ti = useInfraT();
  const [v, setV] = useState(String(cap.matching ?? cap.max_instances));
  const n = Number(v);
  const ok = v.trim() !== '' && Number.isInteger(n) && n >= 1 && n <= cap.ceiling;
  const save = useMutation({
    mutationFn: () => infraSetApi.setMax(cap.set_id!, n),
    onSuccess: onDone,
  });
  return (
    <Modal
      open
      title={ti('s2.cap.dialogTitle', { set: storageSetName(ti, cap.set) })}
      onClose={onClose}
      testId="sto-setmax-dialog"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button
            variant="primary"
            disabled={!ok}
            busy={save.isPending}
            onClick={() => save.mutate()}
            data-testid="sto-setmax-save"
          >
            {ti('s2.cap.save')}
          </Button>
        </>
      }
    >
      <div className="grid gap-3">
        <p className="m-0 text-[13.5px]">{ti('s2.cap.dialogBody')}</p>
        <Field
          label={ti('s2.cap.maxLabel')}
          hint={ti('s2.cap.maxHint', { ceiling: formatNumber(cap.ceiling, 0) })}
        >
          <Input
            type="number"
            dir="ltr"
            inputMode="numeric"
            min={1}
            max={cap.ceiling}
            step={1}
            value={v}
            onChange={(e) => setV(e.target.value)}
            aria-invalid={!ok || undefined}
            className="max-w-[12rem]"
            data-testid="sto-setmax-input"
          />
        </Field>
        <ErrorBox error={save.error} />
      </div>
    </Modal>
  );
}

export function SetCapLine({
  cap,
  admin,
  onChanged,
  testId = 'sto-cap',
}: {
  cap: SetCap;
  admin: boolean;
  /** after the set's limit was changed */
  onChanged?: () => void;
  testId?: string;
}) {
  const ti = useInfraT();
  const [editing, setEditing] = useState(false);
  const set = storageSetName(ti, cap.set);
  const settingName = ti(`limits.name.${cap.setting}`);
  const settingLink = admin ? (
    <Link
      to={`/settings?tab=features#${limitAnchor(cap.setting)}`}
      className="text-accent-ink underline underline-offset-2"
      data-testid={`${testId}-setting`}
    >
      {settingName}
    </Link>
  ) : (
    <span className="font-medium">{settingName}</span>
  );
  return (
    <div
      className="flex min-w-0 items-start gap-1.5 text-[13px] text-status-warning"
      data-testid={testId}
      data-set={cap.set}
      data-limit={cap.limit}
    >
      <span className="mt-0.5 shrink-0">
        <StatusGlyph status="warning" size={14} />
      </span>
      <span className="min-w-0">
        {cap.limit === 'set_max'
          ? ti('s2.cap.setMax', {
              set,
              matching: formatNumber(cap.matching ?? cap.max_instances, 0),
              max: formatNumber(cap.max_instances, 0),
            })
          : ti('s2.cap.queryRows', { set, max: formatNumber(cap.ceiling, 0) })}{' '}
        <span className="text-ink-muted">
          {cap.limit === 'set_max'
            ? ti('s2.cap.raiseSetMax', { ceiling: formatNumber(cap.ceiling, 0) })
            : ti('s2.cap.raiseRows')}{' '}
          {settingLink}
          {!admin && <> {ti('s2.cap.askAdmin')}</>}
        </span>
        {admin && cap.limit === 'set_max' && cap.set_id !== null && (
          <>
            {' '}
            <Button
              size="sm"
              variant="ghost"
              onClick={() => setEditing(true)}
              data-testid={`${testId}-edit`}
            >
              {ti('s2.cap.edit')}
            </Button>
          </>
        )}
      </span>
      {editing && (
        <SetMaxDialog
          cap={cap}
          onClose={() => setEditing(false)}
          onDone={() => {
            setEditing(false);
            onChanged?.();
          }}
        />
      )}
    </div>
  );
}
