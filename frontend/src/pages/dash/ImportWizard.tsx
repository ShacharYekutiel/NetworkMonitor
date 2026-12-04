// [dash-D1] D1-F10: importing a dashboard file (api.md § [dash-D1] Import / export): choose the file
// (parsed as JSON only), the owner and the name → dry run → the mapping preview (each reference of
// the file next to what was found here; ambiguous ones are chosen, any can be left unresolved) →
// apply with the preview's digest.
// [infra-F0] IT-X18: binding references (reason, the widgets / variables using each ref, a picker of
// that template's bindings on another device), the referenced templates with their state, and per
// widget what it will show after the import (api.md § [dash-D1] Import / export, IT-X13 keys; a
// preview without them — older server — renders as before).
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { isApiError } from '../../api/client';
import {
  dashApi,
  type DashboardImportPreview,
  type DashboardImportRequest,
  type DashboardOwnerInput,
  type DashboardRef,
} from '../../api/dashboards';
import { infraApi } from '../../api/infra';
import { OwnerPicker } from '../../components/dash/OwnerPicker';
import { l10n } from '../../components/dash/widgetUtil';
import { StatusGlyph } from '../../components/Status';
import { useTree } from '../../hooks/queries';
import { allDevices } from '../../lib/tree';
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
  cx,
  td,
  th,
} from '../../components/ui';
import { serverText, useInfraT } from '../../i18n/infra';
import { BindingListPicker, useBindingList } from '../../components/dash/pickers/BindingListPicker';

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
          {r.template} · {r.device.name}
          {r.device.host ? ` (${r.device.host})` : ''}
          {r.instance_key ? ` · ${r.instance_key}` : ''}
        </bdi>
      );
  }
}

type Preview = DashboardImportPreview;
type PreviewRef = Preview['refs'][number];
export type AfterProblem = 'not_found' | 'variable_unset' | 'feature_off';
export type FileParts = {
  widgets: { id: string; type: string; title: unknown; raw: string }[];
  variables: { key: string; label: unknown }[];
};

/** The widgets and variables of the chosen file (for titles; nothing is sent from here). */
export function fileParts(json: unknown): FileParts {
  const def = (json as { definition?: { widgets?: unknown; variables?: unknown } } | null)
    ?.definition;
  const ws = Array.isArray(def?.widgets) ? (def.widgets as Record<string, unknown>[]) : [];
  const vs = Array.isArray(def?.variables) ? (def.variables as Record<string, unknown>[]) : [];
  return {
    widgets: ws
      .filter((w) => w && typeof w.id === 'string')
      .map((w) => ({
        id: w.id as string,
        type: String(w.type ?? ''),
        title: w.title,
        raw: JSON.stringify(w),
      })),
    variables: vs
      .filter((v) => v && typeof v.key === 'string')
      .map((v) => ({ key: v.key as string, label: v.label })),
  };
}

/** The id a ref ends up with on apply (null = stored unresolved). */
export function effectiveTarget(
  r: PreviewRef,
  chosen: Record<string, number | null>,
): number | null {
  if (r.ref in chosen) return chosen[r.ref];
  return r.status === 'ambiguous' ? null : (r.match?.id ?? null);
}

/**
 * What each widget will show after the import, from the user's current choices: an unresolved ref
 * → `not_found`; an unresolved variable default → `variable_unset` for the widgets using it; a
 * template not installed → `not_found`; its feature OFF → `feature_off`.
 */
export function afterImport(
  p: Preview,
  chosen: Record<string, number | null>,
  parts: FileParts,
): Map<string, { problem: AfterProblem; variable?: string }[]> {
  const out = new Map<string, { problem: AfterProblem; variable?: string }[]>();
  const add = (id: string, x: { problem: AfterProblem; variable?: string }) => {
    const l = out.get(id) ?? [];
    if (!l.some((y) => y.problem === x.problem && y.variable === x.variable)) l.push(x);
    out.set(id, l);
  };
  for (const r of p.refs) {
    if (effectiveTarget(r, chosen) !== null) continue;
    const used = r.used_by ?? [];
    // for a variable default the server lists the variable ("var:<key>") and the widgets using
    // it: those widgets ask for a value (variable_unset); a widget holding the ref itself (or any
    // widget of a ref no variable uses) shows "not found"
    const direct = JSON.stringify({ ref: r.ref });
    const viaVar = used.some((x) => x.startsWith('var:'));
    for (const u of used) {
      if (u.startsWith('var:')) {
        const key = u.slice(4);
        const needle = JSON.stringify({ var: key });
        for (const w of parts.widgets)
          if (w.raw.includes(needle)) add(w.id, { problem: 'variable_unset', variable: key });
      } else {
        const w = parts.widgets.find((x) => x.id === u);
        if (!viaVar || !w || w.raw.includes(direct)) add(u, { problem: 'not_found' });
      }
    }
  }
  for (const t of p.templates ?? []) {
    if (t.state === 'available') continue;
    for (const w of t.widgets)
      add(w, { problem: t.state === 'feature_off' ? 'feature_off' : 'not_found' });
  }
  return out;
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

function useNames(parts: FileParts) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  return useMemo(() => {
    const widget = (id: string) => {
      const w = parts.widgets.find((x) => x.id === id);
      const own = w ? l10n(w.title as never, i18n.language) : '';
      if (own) return own;
      return ti('dash.imp.untitled', {
        type: w ? ti(`dash.type.${w.type}`, { defaultValue: w.type }) : '',
        id,
      });
    };
    const variable = (key: string) => {
      const v = parts.variables.find((x) => x.key === key);
      return (v ? l10n(v.label as never, i18n.language) : '') || key;
    };
    return { widget, variable };
  }, [parts, ti, i18n.language]);
}

/** "Used by: CPU, Volumes; variable Appliance" for one ref. */
function UsedBy({ ids, names }: { ids: string[]; names: ReturnType<typeof useNames> }) {
  const ti = useInfraT();
  if (!ids.length) return null;
  const items = ids.map((u) =>
    u.startsWith('var:')
      ? ti('dash.imp.variable', { label: names.variable(u.slice(4)) })
      : names.widget(u),
  );
  return (
    <span className="mt-1 block text-[12px] text-ink-muted" data-testid="import-used-by">
      {ti('dash.imp.usedBy')}{' '}
      {items.map((x, i) => (
        <span key={i}>
          {i > 0 && ', '}
          <bdi>{x}</bdi>
        </span>
      ))}
    </span>
  );
}

/**
 * [infra-F0] IT-X21: finds a binding of the ref's template among every visible device's
 * (`GET /api/bindings`, one entry per instance, the server's label); a server without that endpoint
 * keeps the device-then-bindings finder below.
 */
function BindingFinder({
  template,
  onFound,
}: {
  template: string;
  onFound: (opts: { id: number; label: string }[]) => void;
}) {
  const ti = useInfraT();
  const list = useBindingList({ template });
  const [picked, setPicked] = useState<number | null>(null);
  if (list.older) return <DeviceBindingFinder template={template} onFound={onFound} />;
  const text = ti('dash.imp.findBindingAll');
  return (
    <div className="mt-2 grid gap-1 text-[12px] text-ink-muted">
      <span>{text}</span>
      <BindingListPicker
        list={list}
        template={template}
        value={picked}
        label={text}
        onChange={(id) => {
          setPicked(id);
          const b = list.page.data?.items.find((x) => x.id === id);
          if (b) onFound([{ id: b.id, label: b.label }]);
        }}
        testId="import-binding-find"
        emptyOption={ti('dash.vars.choose')}
      />
    </div>
  );
}

/**
 * Before IT-X20 (older server): a binding of the ref's template on a device the user chooses (the
 * device's bindings are read); the label is built like the server's: "device / template (key)".
 */
function DeviceBindingFinder({
  template,
  onFound,
}: {
  template: string;
  onFound: (opts: { id: number; label: string }[]) => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const tree = useTree();
  const devices = tree.data
    ? allDevices(tree.data.groups)
        .map(({ device }) => ({ id: device.id, name: device.name }))
        .sort((a, b) => a.name.localeCompare(b.name))
    : [];
  const [dev, setDev] = useState<number | null>(null);
  const q = useQuery({
    queryKey: ['infra', 'bindings', dev],
    queryFn: () => infraApi.bindings(dev!),
    enabled: dev !== null,
  });
  const mine = useMemo(
    () => (q.data?.items ?? []).filter((b) => b.template_id === template),
    [q.data, template],
  );
  const devName = devices.find((d) => d.id === dev)?.name ?? '';
  useEffect(() => {
    if (!q.data || !mine.length) return;
    onFound(
      mine.map((b) => ({
        id: b.id,
        label: `${devName} / ${l10n(b.template_name, i18n.language)}${b.instance_key ? ` (${b.instance_key})` : ''}`,
      })),
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per answer
  }, [q.data]);
  return (
    <label className="mt-2 block text-[12px] text-ink-muted">
      {ti('dash.imp.findBinding')}
      <Select
        className="mt-1"
        value={dev ?? ''}
        onChange={(e) => setDev(e.target.value ? Number(e.target.value) : null)}
        data-testid="import-binding-device"
      >
        <option value="">{ti('dash.vars.choose')}</option>
        {devices.map((d) => (
          <option key={d.id} value={d.id}>
            {d.name}
          </option>
        ))}
      </Select>
      {q.data && !mine.length && (
        <span className="mt-1 block text-status-warning" data-testid="import-binding-none">
          {ti('dash.imp.notBoundThere')}
        </span>
      )}
    </label>
  );
}

// below 640 px the mapping table's two columns stack, so no select is squeezed to a few letters
const STACK_ROW = 'block sm:table-row';
const STACK_FIRST = 'block max-sm:border-b-0 max-sm:px-5 max-sm:pb-1 sm:table-cell';
const STACK_LAST = 'block max-sm:px-5 max-sm:pt-1 sm:table-cell';

const TEMPLATE_STATUS = { available: 'up', not_installed: 'down', feature_off: 'paused' } as const;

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
  // [infra-F0] bindings found with the binding finder, per ref (added to that ref's options)
  const [found, setFound] = useState<Record<string, { id: number; label: string }[]>>({});
  const { i18n } = useTranslation();
  const parts = useMemo(() => fileParts(file?.json), [file]);
  const names = useNames(parts);
  const after = useMemo(
    () => (preview ? afterImport(preview, chosen, parts) : new Map()),
    [preview, chosen, parts],
  );

  // The request bodies are built in the click handlers and passed to `mutate`: the handler belongs
  // to the committed render, while `useMutation` takes a new `mutationFn` only in a passive effect,
  // so a `mutationFn` closing over state could send the previous render's choices (a click right
  // after a binding was found sent an empty mapping).
  const dry = useMutation({
    mutationFn: (body: Extract<DashboardImportRequest, { dry_run: true }>) =>
      dashApi.importPreview(body),
    onSuccess: (p) => {
      setPreview(p);
      setChosen({});
      setFound({});
      if (!name.trim()) setName(p.name);
    },
  });
  const apply = useMutation({
    mutationFn: (body: Extract<DashboardImportRequest, { dry_run: false }>) =>
      dashApi.importApply(body),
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
              onClick={() =>
                file &&
                dry.mutate({
                  file_name: file.name,
                  file: file.json,
                  owner,
                  ...(name.trim() ? { name: name.trim() } : {}),
                  dry_run: true,
                })
              }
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
                  <li key={i}>
                    {/* IT-X26: the server's {en, he} line (aligned by index), else the plain one */}
                    <bdi dir="auto" data-testid="import-warning">
                      {serverText(w, preview.warnings_l10n?.[i], i18n.language)}
                    </bdi>
                  </li>
                ))}
              </ul>
            </Notice>
          )}
          {preview.refs.length > 0 && (
            <section aria-label={ti('dash.imp.refs')}>
              <h2 className="m-0 mb-2 text-[17px] font-semibold">{ti('dash.imp.refs')}</h2>
              <Table>
                {/* a phone stacks each ref (wanted above match): the selects get the full width */}
                <thead className="hidden sm:table-header-group">
                  <tr>
                    <th className={th}>{ti('dash.imp.wanted')}</th>
                    <th className={th}>{ti('dash.imp.match')}</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.refs.map((r) => {
                    const base = r.status === 'ambiguous' ? r.candidates : r.match ? [r.match] : [];
                    const options = [
                      ...base,
                      ...(found[r.ref] ?? []).filter((o) => !base.some((b) => b.id === o.id)),
                    ];
                    const value =
                      r.ref in chosen
                        ? chosen[r.ref]
                        : r.status === 'ambiguous'
                          ? null
                          : (r.match?.id ?? null);
                    return (
                      <tr
                        key={r.ref}
                        data-testid="import-ref"
                        data-status={r.status}
                        className={STACK_ROW}
                      >
                        <td className={cx(td, STACK_FIRST)}>
                          <span className="block text-[12px] text-ink-muted">
                            {ti(`dash.imp.refKind.${r.wanted.kind}`)}
                          </span>
                          <RefText r={r.wanted} />
                          {r.reason && (
                            <span
                              className="mt-1 block text-[12px] text-status-warning"
                              data-testid="import-reason"
                            >
                              {ti(`dash.imp.reason.${r.reason}`)}
                            </span>
                          )}
                          <UsedBy ids={r.used_by ?? []} names={names} />
                        </td>
                        <td className={cx(td, STACK_LAST)}>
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
                          {r.wanted.kind === 'binding' && (
                            <BindingFinder
                              template={r.wanted.template}
                              onFound={(opts) => {
                                setFound((f) => ({ ...f, [r.ref]: opts }));
                                setChosen((c) => ({ ...c, [r.ref]: opts[0].id }));
                              }}
                            />
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </Table>
            </section>
          )}
          {(preview.templates ?? []).length > 0 && (
            <section aria-labelledby="import-templates-h" data-testid="import-templates">
              <h2 id="import-templates-h" className="m-0 mb-2 text-[17px] font-semibold">
                {ti('dash.imp.templates')}
              </h2>
              <ul className="m-0 grid list-none gap-2 p-0">
                {preview.templates!.map((t) => (
                  <li
                    key={t.template}
                    className="rounded-lg bg-chip px-3 py-2 text-[13.5px]"
                    data-testid="import-template"
                    data-state={t.state}
                  >
                    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
                      <span className="font-medium">
                        <bdi>{t.name ? l10n(t.name, i18n.language) : t.template}</bdi>
                      </span>
                      <span className="inline-flex items-center gap-1 text-ink-muted">
                        <StatusGlyph status={TEMPLATE_STATUS[t.state]} />
                        {ti(`dash.imp.tplState.${t.state}`)}
                      </span>
                    </span>
                    {t.state !== 'available' && <UsedBy ids={t.widgets} names={names} />}
                  </li>
                ))}
              </ul>
            </section>
          )}
          {after.size > 0 && (
            <section aria-labelledby="import-after-h" data-testid="import-after">
              <h2 id="import-after-h" className="m-0 mb-1 text-[17px] font-semibold">
                {ti('dash.imp.afterTitle')}
              </h2>
              <p className="m-0 mb-2 text-[13px] text-ink-muted">{ti('dash.imp.afterHint')}</p>
              <ul className="m-0 grid list-none gap-1 p-0 text-[13.5px]">
                {[...after.entries()].map(([id, probs]) => (
                  <li key={id} data-testid="import-after-widget" data-widget={id}>
                    <bdi className="font-medium">{names.widget(id)}</bdi>
                    {': '}
                    {probs
                      .map((x: { problem: AfterProblem; variable?: string }) =>
                        ti(`dash.imp.after.${x.problem}`, {
                          label: x.variable ? names.variable(x.variable) : '',
                        }),
                      )
                      .join('; ')}
                  </li>
                ))}
              </ul>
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
              onClick={() =>
                file &&
                apply.mutate({
                  file_name: file.name,
                  file: file.json,
                  owner,
                  name: name.trim() || preview.name,
                  dry_run: false,
                  digest: preview.digest,
                  mapping: importMapping(preview, chosen),
                })
              }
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
