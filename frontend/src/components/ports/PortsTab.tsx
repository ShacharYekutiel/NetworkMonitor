import { useEffect, useRef, useState } from 'react';
import { ExportButton } from '../operations/ExportButton';
import { useSearchParams } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk } from '../../api/endpoints';
import type { Device, DeviceClass, DevicePorts, Port } from '../../api/types';
import { useAuth } from '../../hooks/auth';
import { errorMessage } from '../../lib/errors';
import { formatDateTime, formatRelative } from '../../lib/format';
import { onPortsUpdated, refetchIfInvalidated } from '../../lib/liveCache';
import { portDeviceKind } from '../../lib/ports';
import { AlertIcon, InfoIcon, ListIcon, PanelIcon, QuestionIcon, RefreshIcon } from '../icons';
import { useToast } from '../toast';
import { Button, cx, ErrorBox, Loading, Notice } from '../ui';
import { Faceplate, FaceplateLegend } from './Faceplate';
import { HealthStrip } from './HealthStrip';
import { PortList } from './PortList';
import { PortModal } from './PortModal';

export type PortsView = 'faceplate' | 'list';
const REFRESH_TIMEOUT_MS = 90_000;

function StatusLine({ data }: { data: DevicePorts }) {
  const { t } = useTranslation();
  const s = data.status;
  let line: string;
  if (s.running) line = t('ports.collecting');
  else if (!s.last_run_at) line = t('ports.neverRun');
  else if (s.next_run_at)
    line = t('ports.statusLine', {
      ago: formatRelative(s.last_ok_at ?? s.last_run_at),
      next: formatRelative(s.next_run_at),
    });
  else line = t('ports.statusLineNoNext', { ago: formatRelative(s.last_ok_at ?? s.last_run_at) });
  return (
    <div className="text-[13px] text-ink-muted" data-testid="ports-status">
      <span>{line}</span>
      {data.settings.interval_min === 0 && <span> · {t('ports.autoOff')}</span>}
      {s.error && (
        <span className="text-status-down">
          {' '}
          · {t('ports.lastError')}: <bdi dir="ltr">{s.error}</bdi>
        </span>
      )}
    </div>
  );
}

/**
 * The notices above the port list. An empty FDB (no MAC table over SNMP) is a warning only on a switch:
 * a router or firewall normally has no bridge table, so there it is a neutral information line.
 */
export function Hints({ data, deviceClass }: { data: DevicePorts; deviceClass: DeviceClass }) {
  const { t } = useTranslation();
  const hints: { text: string; info?: boolean }[] = [];
  if (data.status.last_run_at && data.status.sources.fdb === 'empty')
    hints.push(
      deviceClass === 'switch'
        ? { text: t('ports.hint.fdbEmptySwitch') }
        : { text: t('ports.hint.fdbEmptyOther'), info: true },
    );
  if (data.status.arp_sources === 0) hints.push({ text: t('ports.hint.noArp') });
  if (data.status.sources.poe === 'unmapped') hints.push({ text: t('ports.hint.poeUnmapped') });
  if (!hints.length) return null;
  return (
    <ul className="m-0 grid list-none gap-2 p-0" data-testid="ports-hints">
      {hints.map((h) => (
        <li
          key={h.text}
          data-kind={h.info ? 'info' : 'warning'}
          className={
            h.info
              ? 'flex items-center gap-2.5 rounded-lg bg-surface-sunken px-4 py-2.5 text-[13.5px] text-ink-muted'
              : 'flex items-center gap-2.5 rounded-lg bg-status-warning-soft px-4 py-2.5 text-[13.5px] text-ink'
          }
        >
          {h.info ? (
            <QuestionIcon size={16} className="shrink-0 text-ink-muted" />
          ) : (
            <AlertIcon size={16} className="shrink-0 text-status-warning" />
          )}
          {h.text}
        </li>
      ))}
    </ul>
  );
}

/**
 * [1.11] What is kept for ports absent from the latest inventory run ("remembered for a port not
 * seen since …"): their settings are not deleted and follow the port by name when it is back.
 */
export function Remembered({ data }: { data: DevicePorts }) {
  const { t } = useTranslation();
  const items = data.remembered ?? [];
  if (!items.length) return null;
  const byIndex = new Map(data.ports.map((p) => [p.if_index, p.name]));
  return (
    <section
      className="flex gap-2.5 rounded-lg bg-surface-sunken px-4 py-2.5 text-[13.5px] text-ink"
      data-testid="ports-remembered"
    >
      <InfoIcon size={16} className="mt-0.5 shrink-0 text-ink-muted" />
      <div className="min-w-0 space-y-1">
        <p className="m-0 font-medium">{t('ports.remembered.title')}</p>
        <p className="m-0 text-ink-muted">{t('ports.remembered.intro')}</p>
        <ul className="m-0 list-disc space-y-0.5 ps-5">
          {items.map((r) => {
            const what: string[] = [];
            if (r.connected_kind)
              what.push(
                t('ports.remembered.kind', {
                  kind: t(`ports.connectedKind.${r.connected_kind}`, {
                    defaultValue: r.connected_kind,
                  }),
                }),
              );
            if (r.important !== null)
              what.push(
                t(r.important ? 'ports.remembered.important' : 'ports.remembered.notImportant'),
              );
            if (r.links) what.push(t('ports.remembered.links', { count: r.links }));
            if (r.conditions) what.push(t('ports.remembered.conditions', { count: r.conditions }));
            const otherName = r.if_index !== null ? byIndex.get(r.if_index) : undefined;
            // port names are isolated (FSI … PDI) so "1/0/1" reads right in an RTL sentence
            const other = otherName ? `\u2068${otherName}\u2069` : undefined;
            what.push(
              r.if_index === null
                ? t('ports.remembered.parked')
                : other && otherName !== r.name
                  ? t('ports.remembered.keptAtOther', {
                      index: r.if_index,
                      other,
                      name: `\u2068${r.name}\u2069`,
                    })
                  : t('ports.remembered.keptAt', { index: r.if_index }),
            );
            const name = `\u2068${r.name}\u2069`;
            return (
              <li key={r.name} data-testid="ports-remembered-item">
                {r.last_seen
                  ? t('ports.remembered.since', { name, when: formatDateTime(r.last_seen) })
                  : t('ports.remembered.sinceUnknown', { name })}
                {' · '}
                {what.join(' · ')}
              </li>
            );
          })}
        </ul>
      </div>
    </section>
  );
}

/** Shown when the inventory is not effective: why, and (admin) a way to switch it on. */
function NotEffective({ device, data }: { device: Device; data?: DevicePorts }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const enable = useMutation({
    mutationFn: () => endpoints.updateDevice(device.id, { port_inventory: 'on' }),
    onSuccess: (d) => {
      qc.setQueryData(qk.device(d.id), d);
      void qc.invalidateQueries({ queryKey: qk.devicePorts(d.id) });
      toast.push('success', t('ports.enabledToast'));
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  const mode = data?.port_inventory ?? device.port_inventory;
  const cls = data?.effective_class ?? device.effective_class;
  return (
    <Notice>
      <div className="space-y-2">
        <p>
          {t('ports.notEffective', {
            mode: t(`inventoryMode.${mode}`),
            cls: t(`deviceClass.${cls}`),
          })}
        </p>
        {mode === 'auto' && <p className="text-xs">{t('ports.notEffectiveAuto')}</p>}
        {isAdmin && mode !== 'on' && (
          <Button
            size="sm"
            variant="primary"
            busy={enable.isPending}
            onClick={() => enable.mutate()}
          >
            {t('ports.enable')}
          </Button>
        )}
      </div>
    </Notice>
  );
}

export function PortsTab({ device }: { device: Device }) {
  const { t } = useTranslation();
  const { isAdmin } = useAuth();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const view: PortsView = params.get('view') === 'list' ? 'list' : 'faceplate';
  const portParam = params.get('port');
  const selected = portParam && /^\d+$/.test(portParam) ? Number(portParam) : null;

  const q = useQuery({
    queryKey: qk.devicePorts(device.id),
    queryFn: () => endpoints.devicePorts(device.id),
    refetchOnWindowFocus: refetchIfInvalidated,
  });

  // Refresh: spinner until ports.updated for this device, or 90 s.
  const [waiting, setWaiting] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () =>
      onPortsUpdated((d) => {
        if (d.device_id !== device.id) return;
        setWaiting(false);
        if (timer.current) clearTimeout(timer.current);
        if (!d.ok) toast.push('error', t('ports.refreshFailed'));
      }),
    [device.id, t, toast],
  );
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const refresh = useMutation({
    mutationFn: () => endpoints.refreshPorts(device.id),
    onSuccess: () => {
      setWaiting(true);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => setWaiting(false), REFRESH_TIMEOUT_MS);
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });

  const setParam = (k: string, v: string | null) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.set('tab', 'ports');
        if (v === null) next.delete(k);
        else next.set(k, v);
        return next;
      },
      { replace: k !== 'port' },
    );
  const openPort = (p: Port) => setParam('port', String(p.if_index));
  const closePort = () => setParam('port', null);

  const data = q.data;
  const busy = waiting || refresh.isPending || !!data?.status.running;

  return (
    <div className="space-y-3" data-testid="ports-tab">
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {data && <HealthStrip items={data.health} />}
      {data && !data.ports_effective && <NotEffective device={device} data={data} />}
      {data && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <StatusLine data={data} />
            <div className="flex flex-wrap items-center gap-2">
              {data.ports.length > 0 && (
                <ExportButton
                  kind="export.ports_csv"
                  params={{ device_id: device.id }}
                  directHref={endpoints.devicePortsCsvUrl(device.id)}
                  label={t('ports.exportCsv')}
                  estimate={false}
                  size="sm"
                  testId="ports-export"
                  mainTestId="ports-csv"
                />
              )}
              {isAdmin && (
                <Button size="sm" busy={busy} onClick={() => refresh.mutate()} disabled={busy}>
                  {!busy && <RefreshIcon size={13} />} {t('ports.refresh')}
                </Button>
              )}
              <div
                className="inline-flex gap-0.5 rounded-[11px] bg-chip p-[3px]"
                role="tablist"
                aria-label={t('ports.viewToggle')}
              >
                {(['faceplate', 'list'] as const).map((v) => (
                  <button
                    key={v}
                    type="button"
                    role="tab"
                    aria-selected={view === v}
                    onClick={() => setParam('view', v === 'faceplate' ? null : v)}
                    className={cx(
                      'inline-flex h-7 items-center gap-1.5 rounded-[8px] px-3 text-[13px] font-medium',
                      view === v
                        ? 'bg-surface text-ink shadow-[0_1px_3px_rgba(0,0,0,0.12)]'
                        : 'text-ink-muted hover:text-ink',
                    )}
                  >
                    {v === 'faceplate' ? <PanelIcon size={14} /> : <ListIcon size={14} />}
                    {t(`ports.view.${v}`)}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <Hints data={data} deviceClass={device.effective_class} />
          <Remembered data={data} />
          {data.ports.length === 0 ? (
            <p className="py-6 text-center text-sm text-ink-muted">
              {data.status.last_run_at ? t('ports.noPorts') : t('ports.noSnapshot')}
            </p>
          ) : view === 'faceplate' ? (
            // the stage breaks out of the page column (BUILD.md § 5), within the main area
            <div className="mx-[min(0px,calc(50%-50cqw+40px))] space-y-3">
              <Faceplate
                ports={data.ports}
                selected={selected}
                onSelect={openPort}
                name={device.name}
                model={device.identity?.model ?? device.identity?.vendor ?? device.description}
                status={device.status}
              />
              <FaceplateLegend kinds={data.ports.some((p) => portDeviceKind(p) !== null)} />
            </div>
          ) : (
            <PortList ports={data.ports} selected={selected} onSelect={openPort} />
          )}
        </div>
      )}
      <PortModal
        deviceId={device.id}
        ifIndex={selected}
        onClose={closePort}
        onOpenPort={(i) => setParam('port', String(i))}
      />
    </div>
  );
}
