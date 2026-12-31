// [1.11 stage B] "Add sensor" by kind, from a service template (api.md § "Add sensor" by kind): the
// instance lists of the device's service links (`sensor-catalog.instance_sets`, only while an
// infrastructure area is ON) and, per list, the objects its last sync found
// (`/sensor-catalog/candidates?source=instance_set`). A candidate is monitored through the existing
// instance endpoint (`monitor: on` creates its sensor now). Read-only toward the device.
import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router';
import { qk } from '../../api/endpoints';
import { qkInfra } from '../../api/infra';
import { linksApi, qkLinks, type Candidate, type CatalogSet } from '../../api/links';
import { errorMessage } from '../../lib/errors';
import { l10n } from '../../lib/templates';
import { useToast } from '../toast';
import { Button, ErrorBox, Field, Loading, Select, TAG, TAG_TONE, cx } from '../ui';

export function InstanceCandidates({ deviceId, sets }: { deviceId: number; sets: CatalogSet[] }) {
  const { t, i18n } = useTranslation();
  const qc = useQueryClient();
  const toast = useToast();
  const [setId, setSetId] = useState<number>(sets[0].set_id);
  const setFieldId = useId(); // [1.11 F] the set field's (i)
  const current = sets.find((s) => s.set_id === setId) ?? sets[0];
  const q = useQuery({
    queryKey: qkLinks.candidates(deviceId, 'instance_set', current.set_id),
    queryFn: () => linksApi.candidates(deviceId, 'instance_set', current.set_id),
    retry: false,
  });
  const monitor = useMutation({
    mutationFn: (c: Candidate) =>
      c.create.via === 'instance'
        ? linksApi.monitorInstance(c.create.set_id, c.create.instance_id)
        : Promise.reject(new Error('not an instance')),
    onSuccess: (_r, c) => {
      void qc.invalidateQueries({ queryKey: ['links', 'candidates', deviceId] });
      void qc.invalidateQueries({ queryKey: ['links', 'links', deviceId] });
      void qc.invalidateQueries({ queryKey: qkInfra.bindingSets(current.link_id) });
      void qc.invalidateQueries({ queryKey: ['sensors'] });
      void qc.invalidateQueries({ queryKey: qk.tree });
      toast.push('success', t('links.add.monitoredToast', { name: c.label }));
    },
    onError: (e) => toast.push('error', errorMessage(t, e)),
  });
  const setName = (s: CatalogSet) =>
    typeof s.name === 'string' ? s.name : l10n(s.name, i18n.language);
  const items = q.data?.items ?? [];
  return (
    <section
      className="grid gap-2 rounded-xl border border-line p-4"
      data-testid="add-instances"
      aria-label={t('links.add.instances')}
    >
      <h3 className="m-0 text-[15px] font-semibold">{t('links.add.instances')}</h3>
      <p className="m-0 text-xs text-ink-muted">{t('links.add.instancesHint')}</p>
      {sets.length > 1 ? (
        <Field
          label={t('links.add.instanceSet')}
          help={{ key: 'help.links.instanceSet', fieldId: setFieldId }}
        >
          <Select
            id={setFieldId}
            value={String(current.set_id)}
            onChange={(e) => setSetId(Number(e.target.value))}
            data-testid="add-instances-set"
          >
            {sets.map((s) => (
              <option key={s.set_id} value={s.set_id}>
                {setName(s)}
              </option>
            ))}
          </Select>
        </Field>
      ) : (
        <p className="m-0 text-[14px] font-medium">
          <bdi dir="auto">{setName(current)}</bdi>
        </p>
      )}
      {q.isLoading && <Loading />}
      <ErrorBox error={q.error} />
      {q.data && !items.length && (
        <p className="m-0 text-[13px] text-ink-muted">{t('links.add.noCandidates')}</p>
      )}
      {items.length > 0 && (
        <ul className="m-0 grid max-h-64 list-none gap-1 overflow-y-auto p-0 text-[13.5px]">
          {items.map((c) => {
            const missing = c.details?.present === false;
            return (
              <li
                key={c.key}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-surface-sunken px-3 py-1.5"
                data-testid="add-instance"
              >
                <span className="min-w-0">
                  <bdi dir="auto">{c.label}</bdi>
                  {missing && (
                    <span className="ms-2 text-xs text-ink-muted">({t('links.add.missing')})</span>
                  )}
                </span>
                {c.existing_sensor_id !== null ? (
                  <Link
                    to={`/sensors/${c.existing_sensor_id}`}
                    className={cx(TAG, TAG_TONE.up, 'hover:underline')}
                  >
                    {t('links.add.monitored')}
                  </Link>
                ) : (
                  <Button
                    size="sm"
                    busy={monitor.isPending && monitor.variables?.key === c.key}
                    onClick={() => monitor.mutate(c)}
                    data-testid="add-instance-monitor"
                  >
                    {t('links.add.monitor')}
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
