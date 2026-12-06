// [dash-D1] D1-F8: the pickers ("variables") of a dashboard (data-model § Variables): key, type
// (device / group), label, default and the group its choices come from.
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { DashVariable, DashWidget } from '../../../api/dashboards';
import { useTree } from '../../../hooks/queries';
import { useInfraT } from '../../../i18n/infra';
import { Button, Field, Input, Modal, Select } from '../../ui';
import { VAR_KEY_RE } from '../palette/defaults';
import { GroupSelect } from '../pickers/SensorPicker';
import { variableOptions } from '../VariablesBar';
import { l10n } from '../widgetUtil';

/** Widgets whose scope (selector or builtin) reads variable `key`. */
export function widgetsUsing(widgets: readonly DashWidget[], key: string): number {
  return widgets.filter((w) => JSON.stringify(w.bind ?? null).includes(`"var":"${key}"`)).length;
}

/** The reason codes of the pickers (empty = fine). */
export function checkVariables(vars: readonly DashVariable[]): Record<number, string[]> {
  const out: Record<number, string[]> = {};
  vars.forEach((v, i) => {
    const e: string[] = [];
    if (!VAR_KEY_RE.test(v.key)) e.push('key_invalid');
    else if (vars.findIndex((x) => x.key === v.key) !== i) e.push('variable_key_duplicate');
    if (!l10n(v.label, 'en').trim()) e.push('label_required');
    if (e.length) out[i] = e;
  });
  return out;
}

export function VariablesEditor({
  variables,
  widgets,
  onApply,
  onClose,
}: {
  variables: readonly DashVariable[];
  widgets: readonly DashWidget[];
  onApply: (v: DashVariable[]) => void;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const tree = useTree();
  const [vars, setVars] = useState<DashVariable[]>(() => variables.map((v) => ({ ...v })));
  const [shown, setShown] = useState<Record<number, string[]>>({});
  const set = (i: number, p: Partial<DashVariable>) =>
    setVars((vs) => vs.map((v, j) => (j === i ? { ...v, ...p } : v)));
  const add = () =>
    setVars((vs) => {
      let n = vs.length + 1;
      while (vs.some((v) => v.key === `v${n}`)) n++;
      return [
        ...vs,
        { key: `v${n}`, type: 'device', label: '', default: null, filter: { group_id: null } },
      ];
    });
  const apply = () => {
    const errs = checkVariables(vars);
    setShown(errs);
    if (!Object.keys(errs).length) onApply(vars);
  };
  return (
    <Modal
      open
      sheet
      title={ti('dash.vars.editTitle')}
      onClose={onClose}
      testId="vars-editor"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button variant="primary" onClick={apply} data-testid="vars-apply">
            {ti('dash.set.apply')}
          </Button>
        </>
      }
    >
      <div className="grid gap-4">
        <p className="m-0 text-[13.5px] text-ink-muted">{ti('dash.vars.intro')}</p>
        {vars.map((v, i) => {
          const used = widgetsUsing(widgets, v.key);
          const filterKey = v.type === 'device' ? 'group_id' : 'parent_group_id';
          const options = tree.data ? variableOptions(tree.data.groups, v) : [];
          return (
            <section key={i} data-testid="var-row" className="grid gap-3 rounded-lg bg-chip p-3">
              {shown[i] && (
                <ul role="alert" className="m-0 list-none text-[13px] text-status-down">
                  {shown[i].map((c) => (
                    <li key={c}>{ti(`dash.code.${c}`)}</li>
                  ))}
                </ul>
              )}
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label={ti('dash.vars.key')} hint={ti('dash.vars.keyHint')}>
                  <Input
                    dir="ltr"
                    data-testid="var-key"
                    maxLength={16}
                    value={v.key}
                    onChange={(e) => set(i, { key: e.target.value })}
                  />
                </Field>
                <Field label={ti('dash.vars.label')}>
                  <Input
                    dir="auto"
                    data-testid="var-label"
                    maxLength={64}
                    value={l10n(v.label, i18n.language)}
                    onChange={(e) => set(i, { label: e.target.value })}
                  />
                </Field>
                <Field label={ti('dash.vars.type')}>
                  <Select
                    data-testid="var-type"
                    value={v.type}
                    onChange={(e) => {
                      const type = e.target.value as 'device' | 'group';
                      set(i, {
                        type,
                        default: null,
                        filter: type === 'device' ? { group_id: null } : { parent_group_id: null },
                      });
                    }}
                  >
                    <option value="device">{ti('dash.vars.typeDevice')}</option>
                    <option value="group">{ti('dash.vars.typeGroup')}</option>
                  </Select>
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={ti('dash.vars.filter')}>
                  <GroupSelect
                    testId="var-filter"
                    value={(v.filter[filterKey] as number | null | undefined) ?? null}
                    noneLabel={ti('dash.vars.filterAll')}
                    onChange={(id) => set(i, { filter: { [filterKey]: id }, default: null })}
                  />
                </Field>
                <Field label={ti('dash.vars.default')}>
                  <Select
                    data-testid="var-default"
                    value={v.default ?? ''}
                    onChange={(e) =>
                      set(i, { default: e.target.value ? Number(e.target.value) : null })
                    }
                  >
                    <option value="">{ti('dash.vars.defaultNone')}</option>
                    {options.map((o) => (
                      <option key={o.id} value={o.id}>
                        {'  '.repeat(o.depth)}
                        {o.label}
                      </option>
                    ))}
                  </Select>
                </Field>
              </div>
              <div className="flex items-center justify-between gap-2 text-[13px] text-ink-muted">
                <span>{used > 0 && ti('dash.vars.inUse', { count: used })}</span>
                <Button
                  size="sm"
                  variant="danger"
                  onClick={() => setVars((vs) => vs.filter((_, j) => j !== i))}
                >
                  {ti('dash.vars.remove')}
                </Button>
              </div>
            </section>
          );
        })}
        <Button className="justify-self-start" onClick={add} data-testid="var-add">
          {ti('dash.vars.add')}
        </Button>
      </div>
    </Modal>
  );
}
