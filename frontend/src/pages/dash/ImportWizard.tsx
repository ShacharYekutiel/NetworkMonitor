// [dash-D1] D1-F10: importing a dashboard file (api.md § [dash-D1] Import / export): choose the file
// (parsed as JSON only), the owner and the name → dry run → the mapping preview (each reference of
// the file next to what was found here; ambiguous ones are chosen, any can be left unresolved) →
// apply with the preview's digest.
import { useState } from 'react';
import { useNavigate } from 'react-router';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { isApiError } from '../../api/client';
import {
  dashApi,
  type DashboardImportPreview,
  type DashboardOwnerInput,
  type DashboardRef,
} from '../../api/dashboards';
import { OwnerPicker } from '../../components/dash/OwnerPicker';
import { WizardSteps } from '../../components/kit';
import { useToast } from '../../components/toast';
import {
  Button,
  ErrorBox,
  Field,
  Input,
  Notice,
  PageHeader,
  Select,
  Table,
  td,
  th,
} from '../../components/ui';
import { useInfraT } from '../../i18n/infra';

/** The wanted reference as text; hosts and paths stay left-to-right. */
export function RefText({ r }: { r: DashboardRef }) {
  switch (r.kind) {
    case 'sensor':
      return (
        <bdi dir="ltr">
          {r.device.name}
          {r.device.host ? ` (${r.device.host})` : ''} · {r.sensor.name} [{r.sensor.type}]
        </bdi>
      );
    case 'device':
      return (
        <bdi dir="ltr">
          {r.name}
          {r.host ? ` (${r.host})` : ''}
        </bdi>
      );
    case 'group':
      return <bdi dir="ltr">{r.path.join(' / ')}</bdi>;
    case 'binding':
      return (
        <bdi dir="ltr">
          {r.template} · {r.device.name} · {r.instance_key}
        </bdi>
      );
  }
}

/** The mapping sent on apply: the user's choice per ref (null = leave unresolved). */
export function importMapping(
  p: DashboardImportPreview,
  chosen: Record<string, number | null>,
): Record<string, number | null> {
  const out: Record<string, number | null> = {};
  for (const r of p.refs) {
    if (r.ref in chosen) out[r.ref] = chosen[r.ref];
    else if (r.status === 'ambiguous') out[r.ref] = null;
  }
  return out;
}

export function ImportWizard() {
  const ti = useInfraT();
  const toast = useToast();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [file, setFile] = useState<{ name: string; json: unknown } | null>(null);
  const [badFile, setBadFile] = useState(false);
  const [owner, setOwner] = useState<DashboardOwnerInput>({ kind: 'personal' });
  const [name, setName] = useState('');
  const [preview, setPreview] = useState<DashboardImportPreview | null>(null);
  const [chosen, setChosen] = useState<Record<string, number | null>>({});

  const dry = useMutation({
    mutationFn: () =>
      dashApi.importPreview({
        file_name: file!.name,
        file: file!.json,
        owner,
        ...(name.trim() ? { name: name.trim() } : {}),
        dry_run: true,
      }),
    onSuccess: (p) => {
      setPreview(p);
      setChosen({});
      if (!name.trim()) setName(p.name);
    },
  });
  const apply = useMutation({
    mutationFn: () =>
      dashApi.importApply({
        file_name: file!.name,
        file: file!.json,
        owner,
        name: name.trim() || preview!.name,
        dry_run: false,
        digest: preview!.digest,
        mapping: importMapping(preview!, chosen),
      }),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ['dashboards', 'list'] });
      toast.push('success', ti('dash.imp.applied'));
      navigate(`/dashboards/${d.id}`);
    },
  });

  const onFile = async (f: File | undefined) => {
    setPreview(null);
    setBadFile(false);
    setFile(null);
    if (!f) return;
    try {
      setFile({ name: f.name, json: JSON.parse(await f.text()) });
    } catch {
      setBadFile(true);
    }
  };

  const step = preview ? 1 : 0;
  return (
    <div className="max-w-4xl" data-testid="import-wizard">
      <PageHeader title={ti('dash.imp.title')} />
      <WizardSteps
        label={ti('dash.imp.title')}
        steps={[ti('dash.imp.file'), ti('dash.imp.preview')]}
        current={step}
        onGo={(i) => i === 0 && setPreview(null)}
      />
      {!preview ? (
        <div className="mt-5 grid gap-4">
          <Field label={ti('dash.imp.file')} hint={ti('dash.imp.fileHint')}>
            <input
              type="file"
              accept="application/json,.json"
              data-testid="import-file"
              onChange={(e) => void onFile(e.target.files?.[0])}
            />
          </Field>
          {badFile && <ErrorBox error={new Error(ti('dash.imp.badFile'))} />}
          <OwnerPicker value={owner} onChange={setOwner} />
          <Field label={ti('dash.imp.name')}>
            <Input
              dir="auto"
              maxLength={128}
              value={name}
              onChange={(e) => setName(e.target.value)}
              data-testid="import-name"
            />
          </Field>
          <ErrorBox error={dry.error} />
          <div>
            <Button
              variant="primary"
              disabled={!file}
              busy={dry.isPending}
              onClick={() => dry.mutate()}
              data-testid="import-preview"
            >
              {ti('dash.imp.preview')}
            </Button>
          </div>
        </div>
      ) : (
        <div className="mt-5 grid gap-4" data-testid="import-preview-step">
          <p className="m-0 text-sm text-ink-muted">
            <bdi>{preview.name}</bdi> · {ti('dash.imp.widgets', { count: preview.widget_count })}
          </p>
          {preview.warnings.length > 0 && (
            <Notice tone="warning">
              <b>{ti('dash.imp.warnings')}</b>
              <ul className="m-0 mt-1 ps-5">
                {preview.warnings.map((w, i) => (
                  <li key={i}>{w}</li>
                ))}
              </ul>
            </Notice>
          )}
          {preview.refs.length > 0 && (
            <section aria-label={ti('dash.imp.refs')}>
              <h2 className="m-0 mb-2 text-[17px] font-semibold">{ti('dash.imp.refs')}</h2>
              <Table>
                <thead>
                  <tr>
                    <th className={th}>{ti('dash.imp.wanted')}</th>
                    <th className={th}>{ti('dash.imp.match')}</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.refs.map((r) => {
                    const options =
                      r.status === 'ambiguous' ? r.candidates : r.match ? [r.match] : [];
                    const value =
                      r.ref in chosen
                        ? chosen[r.ref]
                        : r.status === 'ambiguous'
                          ? null
                          : (r.match?.id ?? null);
                    return (
                      <tr key={r.ref} data-testid="import-ref" data-status={r.status}>
                        <td className={td}>
                          <span className="block text-[12px] text-ink-muted">
                            {ti(`dash.imp.refKind.${r.wanted.kind}`)}
                          </span>
                          <RefText r={r.wanted} />
                        </td>
                        <td className={td}>
                          <span className="mb-1 block text-[12px] text-ink-muted">
                            {ti(`dash.imp.status.${r.status}`)}
                          </span>
                          <Select
                            data-testid={`import-map-${r.ref}`}
                            value={value ?? ''}
                            onChange={(e) =>
                              setChosen((c) => ({
                                ...c,
                                [r.ref]: e.target.value ? Number(e.target.value) : null,
                              }))
                            }
                          >
                            <option value="">{ti('dash.imp.leave')}</option>
                            {options.map((o) => (
                              <option key={o.id} value={o.id}>
                                {o.label}
                              </option>
                            ))}
                          </Select>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </Table>
            </section>
          )}
          {isApiError(apply.error) && apply.error.code === 'import_digest_mismatch' ? (
            <ErrorBox error={new Error(ti('dash.imp.digest'))} />
          ) : (
            <ErrorBox error={apply.error} />
          )}
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => setPreview(null)}>{ti('dash.imp.back')}</Button>
            <Button
              variant="primary"
              busy={apply.isPending}
              onClick={() => apply.mutate()}
              data-testid="import-apply"
            >
              {ti('dash.imp.apply')}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
