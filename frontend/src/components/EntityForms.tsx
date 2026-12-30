import { useFeatures } from '../hooks/features';
import { isIp, parseList } from '../lib/logs';
import { useEffect, useMemo, useState, type FormEvent } from 'react';
import { useInitOnOpen } from '../hooks/initOnOpen';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { endpoints, qk, type DeviceInput, type GroupInput } from '../api/endpoints';
import { INVENTORY_MODES } from '../api/types';
import type { Device, DependencyInput, Group, InventoryMode, SensorType } from '../api/types';
import { useTree } from '../hooks/queries';
import { descendantGroupIds, findGroup, flattenGroups } from '../lib/tree';
import { SshSection } from './configbackup/SshEditor';
import { sshFormToInput } from '../lib/configBackup';
import {
  SnmpCredentialsSection,
  SshCredentialsPicker,
  useNodeCredentials,
} from './NodeCredentials';
import type { BackupMode } from '../api/types3';
import {
  DependencyEditor,
  dependencyInputFrom,
  dependencyToInput,
  useDeviceNames,
} from './Dependency';
import { NoiseOverrideFields } from './noise/NoiseOverride';
import { noiseFormErrors, noiseFormFrom, noiseFormToInput } from '../lib/noiseOverride';
import { GroupingOverrideFields } from './grouping/GroupingOverride';
import {
  groupingFormErrors,
  groupingFormFrom,
  groupingFormToInput,
  hasGroupingErrors,
} from '../lib/groupingOverride';
import { useToast } from './toast';
import {
  Button,
  Checkbox,
  ErrorBox,
  Field,
  Input,
  Modal,
  ModalActions,
  Select,
  Textarea,
} from './ui';
import { useInfraKindField } from './infra/server/InfraKindField';
import { useHttpApiNodeField } from './infra/credentials/NodeHttpApiSection';
import { nodeSaveErrorText, useNodeSave, withoutCreateOnly } from './infra/credentials/nodeSave';
import { useInfraT } from '../i18n/infra';
import { LabelWithHelp, useHelpFieldId } from './HelpTip';

export function GroupSelect({
  value,
  onChange,
  exclude = [],
  allowRoot,
  rootLabel,
  id,
}: {
  value: number | null;
  onChange: (v: number | null) => void;
  exclude?: number[];
  allowRoot?: boolean;
  /** label of the empty option (default: "none — top level") */
  rootLabel?: string;
  /** [help] set by <Field help> while the help is on */
  id?: string;
}) {
  const { t } = useTranslation();
  const { data } = useTree();
  const opts = flattenGroups(data?.groups ?? []).filter((x) => !exclude.includes(x.group.id));
  return (
    <Select
      id={id}
      value={value === null ? '' : String(value)}
      onChange={(e) => onChange(e.target.value === '' ? null : Number(e.target.value))}
    >
      {allowRoot && <option value="">{rootLabel ?? t('groups.noParent')}</option>}
      {opts.map(({ group, depth }) => (
        <option key={group.id} value={group.id}>
          {'  '.repeat(depth)}
          {group.name}
        </option>
      ))}
    </Select>
  );
}

/** [2b-3] most additional source addresses of a device (backend MAX_SOURCE_ADDRESSES) */
export const SOURCE_ADDRESSES_MAX = 16;

export function GroupFormModal({
  open,
  onClose,
  group,
  parentId,
}: {
  open: boolean;
  onClose: () => void;
  group?: Group;
  parentId?: number | null;
}) {
  const { t } = useTranslation();
  const ti = useInfraT(); // [infra-F0] IT-X19
  const qc = useQueryClient();
  const toast = useToast();
  const { data: tree } = useTree();
  const [name, setName] = useState('');
  const [parent, setParent] = useState<number | null>(null);
  const [description, setDescription] = useState('');
  const [sortOrder, setSortOrder] = useState('0');
  const [dep, setDep] = useState<DependencyInput>(dependencyInputFrom(null));
  const creds = useNodeCredentials(group, open);
  // [infra-F0] F0-F3 `http_api` credentials: shown and saved only while an infra area is ON
  const httpCreds = useHttpApiNodeField('groups', group, open);
  const [noise, setNoise] = useState(noiseFormFrom(null)); // [if-noise]
  const noiseErr = noiseFormErrors(noise);
  const [grouping, setGrouping] = useState(groupingFormFrom(null)); // [grouping]
  const groupingBad = hasGroupingErrors(groupingFormErrors(grouping));
  const deviceName = useDeviceNames();
  // [1.8.1] the group as the form opened: the base of the "only what changed" keys
  const [base, setBase] = useState<Group | undefined>(group);

  // Filled once per open: a refetch / WS patch of the group must not replace unsaved edits.
  useInitOnOpen(open, group?.id ?? `new:${parentId ?? ''}`, () => {
    setBase(group);
    setNoise(noiseFormFrom(group?.event_noise));
    setGrouping(groupingFormFrom(group?.alert_grouping));
    setDep(dependencyInputFrom(group?.dependency));
    setName(group?.name ?? '');
    setParent(group ? group.parent_id : (parentId ?? null));
    setDescription(group?.description ?? '');
    setSortOrder(String(group?.sort_order ?? 0));
  });

  const exclude = useMemo(() => {
    if (!group || !tree) return [];
    const g = findGroup(tree.groups, group.id);
    return g ? descendantGroupIds(g) : [group.id];
  }, [group, tree]);

  // [infra-F0] IT-X19: a retry after a failed credential PUT never creates the group twice
  const saveGroup = useNodeSave({
    open,
    existing: creds.saved,
    create: endpoints.createGroup,
    update: endpoints.updateGroup,
    saveCreds: httpCreds.save, // [infra-F0] a PUT only when that choice changed
    onNodeSaved: () => void qc.invalidateQueries({ queryKey: qk.tree }),
  });
  const m = useMutation({
    mutationFn: saveGroup,
    onSuccess: (g) => {
      qc.setQueryData(qk.group(g.id), g);
      void qc.invalidateQueries({ queryKey: qk.tree });
      void qc.invalidateQueries({ queryKey: ['groups'] });
      toast.push('success', t('common.saved'));
      onClose();
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!creds.valid || !httpCreds.valid) return;
    const body: GroupInput = {
      name: name.trim(),
      parent_id: parent,
      description,
      sort_order: Number(sortOrder) || 0,
      dependency: dependencyToInput(dep),
      // [profiles] a kind is sent only when the user changed it (api.md § Groups and devices)
      ...creds.patch(),
    };
    if (noiseErr.polls || noiseErr.minS) return;
    const eventNoise = noiseFormToInput(noise, base?.event_noise); // [if-noise] only changes
    if (eventNoise) body.event_noise = eventNoise;
    if (groupingBad) return;
    const alertGrouping = groupingFormToInput(grouping, base?.alert_grouping); // [grouping]
    if (alertGrouping) body.alert_grouping = alertGrouping;
    m.mutate(body);
  };

  return (
    <Modal open={open} onClose={onClose} title={group ? t('groups.edit') : t('groups.add')} wide>
      <form onSubmit={submit} className="space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label={t('common.name')} required help="help.group.name">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={128}
              autoFocus
            />
          </Field>
          <Field label={t('groups.parent')} help="help.group.parent">
            <GroupSelect value={parent} onChange={setParent} exclude={exclude} allowRoot />
          </Field>
          <Field
            label={t('common.description')}
            className="sm:col-span-2"
            help="help.group.description"
          >
            <Textarea
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
          <Field label={t('common.sortOrder')} help="help.group.sortOrder">
            <Input
              type="number"
              value={sortOrder}
              onChange={(e) => setSortOrder(e.target.value)}
              dir="ltr"
            />
          </Field>
        </div>
        <SnmpCredentialsSection state={creds} forGroup nodeName={group?.name ?? name} />
        <SshSection startOpen={creds.sshChoice.mode !== 'inherit'}>
          <SshCredentialsPicker state={creds} forGroup nodeName={group?.name ?? name} />
        </SshSection>
        {httpCreds.node}
        <DependencyEditor value={dep} onChange={setDep} forGroup />
        <NoiseOverrideFields
          value={noise}
          onChange={setNoise}
          level="group"
          selfId={group?.id}
          effective={group?.effective_event_noise}
        />
        <GroupingOverrideFields
          value={grouping}
          onChange={setGrouping}
          level="group"
          selfId={group?.id}
          effective={group?.effective_alert_grouping}
        />
        <ErrorBox
          error={m.error}
          format={(tf, e) => nodeSaveErrorText(tf, ti, e, 'group', { deviceName })}
        />
        <ModalActions>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            type="submit"
            variant="primary"
            busy={m.isPending}
            disabled={
              (dep.mode === 'device' && dep.device_id === null) ||
              !creds.valid ||
              !httpCreds.valid ||
              noiseErr.polls ||
              noiseErr.minS ||
              groupingBad
            }
          >
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

const AUTO_SENSORS: SensorType[] = ['ping', 'snmp_system', 'snmp_cpu', 'snmp_memory'];

export function DeviceFormModal({
  open,
  onClose,
  device,
  groupId,
  onCreated,
  initial,
}: {
  open: boolean;
  onClose: () => void;
  device?: Device;
  groupId?: number;
  onCreated?: (d: Device) => void;
  /** [2b-1] prefill for a new device (e.g. "Add as device" from the topology map) */
  initial?: { name?: string; host?: string; description?: string };
}) {
  const { t } = useTranslation();
  const autoId = useHelpFieldId();
  const ti = useInfraT(); // [infra-F0] IT-X19
  const qc = useQueryClient();
  const toast = useToast();
  const { data: tree } = useTree();
  const [group, setGroup] = useState<number | null>(null);
  const [name, setName] = useState('');
  const [host, setHost] = useState('');
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [sortOrder, setSortOrder] = useState('0');
  const creds = useNodeCredentials(device, open);
  const [auto, setAuto] = useState<SensorType[]>(['ping']);
  const [dep, setDep] = useState<DependencyInput>(dependencyInputFrom(null));
  const [portInv, setPortInv] = useState<InventoryMode>('auto');
  const [arp, setArp] = useState<InventoryMode>('auto');
  const [sources, setSources] = useState('');
  const [backupMode, setBackupMode] = useState<BackupMode>('auto');
  const [driver, setDriver] = useState('');
  const [noise, setNoise] = useState(noiseFormFrom(null)); // [if-noise]
  const noiseErr = noiseFormErrors(noise);
  const [grouping, setGrouping] = useState(groupingFormFrom(null)); // [grouping]
  const groupingBad = hasGroupingErrors(groupingFormErrors(grouping));
  const { features } = useFeatures();
  const showSources = features.traps || features.syslog;
  const srcList = parseList(sources);
  const srcErr = srcList.length > SOURCE_ADDRESSES_MAX || srcList.some((x) => !isIp(x));
  const deviceName = useDeviceNames();
  const infraKind = useInfraKindField(device, open); // [infra-F0] shown only while an infra area is ON
  // [infra-F0] F0-F3, same rule; [1.11 stage G] only the sections for the form's kind
  const httpCreds = useHttpApiNodeField('devices', device, open, infraKind.value);
  // [1.8.1] the device as the form opened: the base of the "only what changed" keys
  const [base, setBase] = useState<Device | undefined>(device);

  // Filled once per open: a refetch / WS patch of the device (status, a profile rename, …) must
  // not replace unsaved edits.
  useInitOnOpen(open, device?.id ?? `new:${groupId ?? ''}`, () => {
    setBase(device);
    setGroup(device?.group_id ?? groupId ?? tree?.groups[0]?.id ?? null);
    setName(device?.name ?? initial?.name ?? '');
    setHost(device?.host ?? initial?.host ?? '');
    setDescription(device?.description ?? initial?.description ?? '');
    setDep(dependencyInputFrom(device?.dependency));
    setEnabled(device?.enabled ?? true);
    setSortOrder(String(device?.sort_order ?? 0));
    setAuto(['ping']);
    setPortInv(device?.port_inventory ?? 'auto');
    setArp(device?.arp_collect ?? 'auto');
    setSources((device?.source_addresses ?? []).join('\n'));
    setBackupMode(device?.config_backup ?? 'auto');
    setDriver(device?.config_backup_driver ?? '');
    setNoise(noiseFormFrom(device?.event_noise));
    setGrouping(groupingFormFrom(device?.alert_grouping));
  });
  // Opened before the tree had loaded, the target group stayed empty and Save stayed disabled:
  // the first group becomes the default as soon as the tree is there (as the discovery profile).
  useEffect(() => {
    if (open && group === null && !device && groupId === undefined && tree?.groups.length)
      setGroup(tree.groups[0].id);
  }, [open, group, device, groupId, tree]);

  // [infra-F0] IT-X19: a retry after a failed credential PUT never creates the device twice
  const saveDevice = useNodeSave({
    open,
    existing: creds.saved,
    create: endpoints.createDevice,
    update: endpoints.updateDevice,
    saveCreds: httpCreds.save, // [infra-F0] a PUT only when that choice changed
    forUpdate: withoutCreateOnly,
    onNodeSaved: () => void qc.invalidateQueries({ queryKey: qk.tree }),
  });
  const m = useMutation({
    mutationFn: saveDevice,
    onSuccess: (d) => {
      qc.setQueryData(qk.device(d.id), d);
      void qc.invalidateQueries({ queryKey: qk.tree });
      void qc.invalidateQueries({ queryKey: ['devices'] });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      toast.push('success', t('common.saved'));
      onClose();
      if (!device) onCreated?.(d);
    },
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (group === null) return;
    const body: DeviceInput = {
      group_id: group,
      name: name.trim(),
      host: host.trim(),
      description,
      enabled,
      sort_order: Number(sortOrder) || 0,
      dependency: dependencyToInput(dep),
    };
    // [2b-2] Sent only when changed (a change makes the device due for a port run at once).
    if (portInv !== (base?.port_inventory ?? 'auto')) body.port_inventory = portInv;
    if (arp !== (base?.arp_collect ?? 'auto')) body.arp_collect = arp;
    if (!device) body.auto_sensors = auto;
    // [3] SSH credentials / backup mode / driver: sent only when set or changed
    // [profiles] SNMP / SSH: a kind is sent only when the user changed it
    if (!creds.valid || !httpCreds.valid) return;
    Object.assign(body, creds.patch(), infraKind.patch());
    if (backupMode !== (base?.config_backup ?? 'auto')) body.config_backup = backupMode;
    if ((driver || null) !== (base?.config_backup_driver ?? null))
      body.config_backup_driver = driver || null;
    // [if-noise] event-log noise protection: only the keys that changed
    if (noiseErr.polls || noiseErr.minS) return;
    const eventNoise = noiseFormToInput(noise, base?.event_noise);
    if (eventNoise) body.event_noise = eventNoise;
    // [grouping] alert grouping override: only the keys that changed
    if (groupingBad) return;
    const alertGrouping = groupingFormToInput(grouping, base?.alert_grouping);
    if (alertGrouping) body.alert_grouping = alertGrouping;
    // [2b-3] sent only while traps/syslog are on (the field is hidden otherwise)
    if (showSources) {
      if (srcErr) return;
      body.source_addresses = srcList;
    }
    m.mutate(body);
  };

  return (
    <Modal open={open} onClose={onClose} title={device ? t('devices.edit') : t('devices.add')} wide>
      <form onSubmit={submit} className="space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label={t('common.name')} required help="help.device.name">
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              maxLength={128}
              autoFocus
            />
          </Field>
          <Field
            label={t('devices.host')}
            hint={t('devices.hostHint')}
            required
            help="help.device.host"
          >
            <Input
              value={host}
              onChange={(e) => setHost(e.target.value)}
              required
              maxLength={255}
              dir="ltr"
            />
          </Field>
          <Field label={t('devices.group')} required help="help.device.group">
            <GroupSelect value={group} onChange={setGroup} />
          </Field>
          <Field label={t('common.sortOrder')} help="help.device.sortOrder">
            <Input
              type="number"
              value={sortOrder}
              onChange={(e) => setSortOrder(e.target.value)}
              dir="ltr"
            />
          </Field>
          <Field
            label={t('common.description')}
            className="sm:col-span-2"
            help="help.device.description"
          >
            <Textarea
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
          {infraKind.node}
          <div className="sm:col-span-2">
            <Checkbox
              label={t('devices.enabled')}
              checked={enabled}
              onChange={setEnabled}
              help="help.device.enabled"
            />
          </div>
        </div>
        <SnmpCredentialsSection state={creds} forGroup={false} nodeName={device?.name ?? name} />
        <SshSection
          startOpen={creds.sshChoice.mode !== 'inherit'}
          deviceId={device?.id}
          testCredentials={
            creds.sshManualActive && creds.sshChoice.manualTouched
              ? (sshFormToInput({ ...creds.ssh, own: true }) ?? undefined)
              : undefined
          }
          testDisabled={creds.sshManualActive && !creds.valid}
          mode={backupMode}
          onMode={setBackupMode}
          driver={driver}
          onDriver={setDriver}
        >
          <SshCredentialsPicker state={creds} forGroup={false} nodeName={device?.name ?? name} />
        </SshSection>
        {httpCreds.node}
        <DependencyEditor
          value={dep}
          onChange={setDep}
          selfDeviceId={device?.id}
          effective={device ? device.effective_dependency : undefined}
        />
        {showSources && (
          <Field
            label={t('devices.sourceAddresses')}
            help="help.device.sourceAddresses"
            hint={
              srcErr ? (
                <span className="text-status-down">{t('devices.sourceAddressesErr')}</span>
              ) : (
                t('devices.sourceAddressesHint')
              )
            }
          >
            <Textarea
              rows={2}
              value={sources}
              onChange={(e) => setSources(e.target.value)}
              dir="ltr"
              className="font-mono"
              placeholder="10.0.0.12"
            />
          </Field>
        )}
        {showSources && !!device?.source_address_conflicts?.length && (
          <ul className="space-y-0.5 rounded-md bg-status-warning-soft px-3 py-2 text-xs text-status-warning">
            {device.source_address_conflicts.map((c) => (
              <li key={`${c.address}-${c.device_id}`}>
                {t('devices.sourceConflict', { address: c.address, device: c.device_name })}
              </li>
            ))}
          </ul>
        )}
        <NoiseOverrideFields
          value={noise}
          onChange={setNoise}
          level="device"
          selfId={device?.id}
          effective={device?.effective_event_noise}
        />
        <GroupingOverrideFields
          value={grouping}
          onChange={setGrouping}
          level="device"
          selfId={device?.id}
          effective={device?.effective_alert_grouping}
        />
        <InventoryFields
          device={device}
          portInventory={portInv}
          arpCollect={arp}
          onPortInventory={setPortInv}
          onArpCollect={setArp}
        />
        {!device && (
          <fieldset className="rounded-lg border border-line px-4 py-3.5" id={autoId}>
            <legend className="px-1 text-xs font-semibold text-ink-muted">
              <LabelWithHelp helpKey="help.device.autoSensors" fieldId={autoId}>
                {t('devices.autoSensors')}
              </LabelWithHelp>
            </legend>
            <div className="flex flex-wrap gap-4">
              {AUTO_SENSORS.map((s) => (
                <Checkbox
                  key={s}
                  label={t(`sensorType.${s}`)}
                  checked={auto.includes(s)}
                  onChange={(v) => setAuto((a) => (v ? [...a, s] : a.filter((x) => x !== s)))}
                />
              ))}
            </div>
          </fieldset>
        )}
        <ErrorBox
          error={m.error}
          format={(tf, e) => nodeSaveErrorText(tf, ti, e, 'device', { deviceName })}
        />
        <ModalActions>
          <Button onClick={onClose}>{t('common.cancel')}</Button>
          <Button
            type="submit"
            variant="primary"
            busy={m.isPending}
            disabled={
              group === null ||
              (dep.mode === 'device' && dep.device_id === null) ||
              (showSources && srcErr) ||
              !creds.valid ||
              !httpCreds.valid ||
              noiseErr.polls ||
              noiseErr.minS ||
              groupingBad
            }
          >
            {t('common.save')}
          </Button>
        </ModalActions>
      </form>
    </Modal>
  );
}

/** [2b-2] Port inventory / ARP collection modes with the effective state of a saved device. */
function InventoryFields({
  device,
  portInventory,
  arpCollect,
  onPortInventory,
  onArpCollect,
}: {
  device?: Device;
  portInventory: InventoryMode;
  arpCollect: InventoryMode;
  onPortInventory: (m: InventoryMode) => void;
  onArpCollect: (m: InventoryMode) => void;
}) {
  const { t } = useTranslation();
  const effective = (
    mode: InventoryMode,
    saved: InventoryMode | undefined,
    on: boolean | undefined,
  ) => {
    // The effective state is known only for the saved mode.
    if (!device || saved !== mode || on === undefined) return t('device.inventoryHint');
    const state = on ? t('device.effectiveOn') : t('device.effectiveOff');
    return mode === 'auto'
      ? t('device.effectiveAuto', { state, cls: t(`deviceClass.${device.effective_class}`) })
      : state;
  };
  return (
    <fieldset className="rounded-lg border border-line px-4 py-3.5">
      <legend className="px-1 text-xs font-semibold text-ink-muted">{t('device.inventory')}</legend>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field
          label={t('device.portInventory')}
          help="help.device.portInventory"
          hint={effective(portInventory, device?.port_inventory, device?.ports_effective)}
        >
          <Select
            value={portInventory}
            onChange={(e) => onPortInventory(e.target.value as InventoryMode)}
          >
            {INVENTORY_MODES.map((m) => (
              <option key={m} value={m}>
                {t(`inventoryMode.${m}`)}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label={t('device.arpCollect')}
          help="help.device.arpCollect"
          hint={effective(arpCollect, device?.arp_collect, device?.arp_effective)}
        >
          <Select
            value={arpCollect}
            onChange={(e) => onArpCollect(e.target.value as InventoryMode)}
          >
            {INVENTORY_MODES.map((m) => (
              <option key={m} value={m}>
                {t(`inventoryMode.${m}`)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
    </fieldset>
  );
}
