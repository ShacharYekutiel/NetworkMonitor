// [infra-F0] IT-X4: the "Protections" subheading of Settings › Features › "Infrastructure and
// dashboards" (architecture § IT.3.12). [1.11 stage D] (api.md § [1.11 stage D] "Protections (8)";
// design-1.11 §5, owner decision H2): the 13 switches of 1.10 are 8 now, read from
// GET /api/infra/protections in the contract's order. Two of them merge several 1.10 switches
// (`merged_from`, each named with its 1.10 title) and cover areas; an area that a 1.10 install had
// turned off keeps that behaviour as an exception, listed under the protection with "End exception"
// (admin, after a confirmation: it cannot be undone). A protection with an exception is never shown
// as simply "On". Writes: PUT /api/settings {key: bool}; turning on user SQL asks for confirmation
// repeating the warning (the read-only check is not a guarantee).
import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { SettingsInput } from '../../../api/types';
import {
  qkStageD,
  stageDApi,
  type Protection,
  type ProtectionException,
} from '../../../api/fewerToggles';
import { useAuth } from '../../../hooks/auth';
import { useInfraT } from '../../../i18n/infra';
import { formatDateTime } from '../../../lib/format';
import { HelpTip } from '../../HelpTip';
import { Toggle, useSaveSettings } from '../../features/common';
import { useToast } from '../../toast';
import { Button, ConfirmDialog, cx, ErrorBox, Loading } from '../../ui';

export const INFRA_PROTECTIONS_ANCHOR = 'infra-protections';

/** The status word of a row: a merged protection with an exception is not plainly "On". */
export function protectionState(
  p: Pick<Protection, 'value' | 'exceptions'>,
): 'on' | 'partial' | 'off' {
  if (!p.value) return 'off';
  return p.exceptions.length > 0 ? 'partial' : 'on';
}

function ExceptionRow({
  p,
  x,
  onEnd,
}: {
  p: Protection;
  x: ProtectionException;
  onEnd?: () => void;
}) {
  const ti = useInfraT();
  const btnId = `protect-end-${p.key}-${x.area}`;
  return (
    <li
      className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px]"
      data-testid="protection-exception"
      data-area={x.area}
    >
      <span className="inline-flex items-center gap-1.5 text-status-warning">
        <span aria-hidden="true">▲</span>
        {ti('protect.exception', {
          area: ti(`protect.area.${x.area}`, { defaultValue: x.area }),
          from: ti(`protect.name.${x.from_key}`, { defaultValue: x.from_key }),
        })}
      </span>
      {x.since && (
        <span className="text-ink-muted">
          {ti('protect.exceptionSince', { time: formatDateTime(x.since) })}
        </span>
      )}
      {onEnd && (
        <span className="inline-flex items-center gap-1">
          <Button size="sm" id={btnId} onClick={onEnd} data-testid="protection-end">
            {ti('protect.end')}
          </Button>
          <HelpTip helpKey="help.protections.endException" fieldId={btnId} />
        </span>
      )}
    </li>
  );
}

export function InfraProtections() {
  const ti = useInfraT();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: qkStageD.protections, queryFn: stageDApi.protections });
  const save = useSaveSettings({ toast: false });
  const [pending, setPending] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [ending, setEnding] = useState<{ p: Protection; x: ProtectionException } | null>(null);
  const [errors, setErrors] = useState<Record<string, unknown>>({});
  const write = (key: string, on: boolean) => {
    setPending(key);
    setErrors((e) => ({ ...e, [key]: null }));
    save.mutate({ [key]: on } as unknown as SettingsInput, {
      onSuccess: () => void qc.invalidateQueries({ queryKey: qkStageD.protections }),
      onError: (e) => setErrors((x) => ({ ...x, [key]: e })),
      onSettled: () => {
        setPending(null);
        setConfirm(false);
      },
    });
  };
  const end = useMutation({
    mutationFn: ({ key, area }: { key: string; area: string }) => stageDApi.endException(key, area),
    onSuccess: (r) => {
      qc.setQueryData(qkStageD.protections, r);
      void qc.invalidateQueries({ queryKey: ['settings'] });
      toast.push('success', ti('protect.endDone'));
      setEnding(null);
    },
  });
  const toggle = (key: string, on: boolean) =>
    key === 'infra_user_sql_allowed' && on ? setConfirm(true) : write(key, on);
  const list = (keys: string[], prefix: string) =>
    keys.map((k) => ti(`${prefix}.${k}`, { defaultValue: k })).join(', ');
  const items = q.data?.items ?? [];
  return (
    <section
      id={INFRA_PROTECTIONS_ANCHOR}
      className="scroll-mt-24 border-t border-line"
      data-testid="infra-protections"
    >
      <h3 className="m-0 px-4 pb-1 pt-3 text-[13px] font-semibold uppercase tracking-wide text-ink-muted">
        {ti('protect.title')}
      </h3>
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} className="mx-4 my-2" />
      <ul className="divide-y divide-line">
        {items.map((p) => {
          const st = protectionState(p);
          const name = ti(`protect.name.${p.key}`, { defaultValue: p.key });
          return (
            <li
              key={p.key}
              className="flex items-start gap-3 px-4 py-3"
              data-protection={p.key}
              data-state={st}
            >
              <div className="pt-0.5">
                <Toggle
                  checked={p.value}
                  onChange={(on) => toggle(p.key, on)}
                  label={name}
                  busy={pending === p.key}
                  disabled={!isAdmin}
                />
              </div>
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex flex-wrap items-baseline gap-2">
                  <span className="font-medium">{name}</span>
                  <span
                    className={cx(
                      'text-xs',
                      st === 'on'
                        ? 'text-status-up'
                        : st === 'partial'
                          ? 'text-status-warning'
                          : 'text-ink-muted',
                    )}
                    data-testid="protection-state"
                  >
                    {ti(`protect.state.${st}`)}
                  </span>
                </div>
                <p
                  className={cx(
                    'text-sm',
                    p.key === 'infra_user_sql_allowed' ? 'text-status-warning' : 'text-ink-muted',
                  )}
                >
                  {ti(`protect.desc.${p.key}`, { defaultValue: '' })}
                </p>
                {p.areas.length > 0 && (
                  <p className="m-0 text-xs text-ink-muted" data-testid="protection-areas">
                    {ti('protect.appliesTo', { list: list(p.areas, 'protect.area') })}
                  </p>
                )}
                {p.merged_from.length > 0 && (
                  <p className="m-0 text-xs text-ink-subtle" data-testid="protection-merged">
                    {ti('protect.mergedFrom', { list: list(p.merged_from, 'protect.name') })}
                  </p>
                )}
                {p.exceptions.length > 0 && (
                  <div className="grid gap-1 pt-1" data-testid="protection-exceptions">
                    <span className="text-xs font-medium text-ink-muted">
                      {ti('protect.exceptionsTitle')}
                    </span>
                    <ul className="m-0 grid list-none gap-1 p-0">
                      {p.exceptions.map((x) => (
                        <ExceptionRow
                          key={x.area}
                          p={p}
                          x={x}
                          onEnd={isAdmin ? () => setEnding({ p, x }) : undefined}
                        />
                      ))}
                    </ul>
                  </div>
                )}
                {!!errors[p.key] && <ErrorBox error={errors[p.key]} className="mt-1" />}
              </div>
            </li>
          );
        })}
      </ul>
      <ConfirmDialog
        open={confirm}
        title={ti('protect.confirmTitle')}
        message={ti('protect.desc.infra_user_sql_allowed')}
        confirmLabel={ti('protect.confirm')}
        onConfirm={() => write('infra_user_sql_allowed', true)}
        onClose={() => setConfirm(false)}
        busy={pending === 'infra_user_sql_allowed'}
      />
      <ConfirmDialog
        open={ending !== null}
        title={
          ending
            ? ti('protect.endTitle', {
                area: ti(`protect.area.${ending.x.area}`, { defaultValue: ending.x.area }),
              })
            : ''
        }
        message={
          ending
            ? ti('protect.endBody', {
                name: ti(`protect.name.${ending.p.key}`, { defaultValue: ending.p.key }),
                area: ti(`protect.area.${ending.x.area}`, { defaultValue: ending.x.area }),
              })
            : ''
        }
        confirmLabel={ti('protect.endDo')}
        onConfirm={() => ending && end.mutate({ key: ending.p.key, area: ending.x.area })}
        onClose={() => {
          setEnding(null);
          end.reset();
        }}
        busy={end.isPending}
        error={end.error}
      />
    </section>
  );
}
