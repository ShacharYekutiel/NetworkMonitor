// [dash-D1] D1-F8: the settings sheet of one widget (a bottom sheet on a phone): title, what it shows
// (pickers, never ids) and its options per type (data-model § Options per type). Apply checks the
// form (checkWidget) and puts the widget into the draft; server errors (`details[].code`) of the
// last save are shown on top.
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type {
  BuiltinBlock,
  ChartRange,
  DashSelector,
  DashVariable,
  DashWidget,
} from '../../../api/dashboards';
import { BUILTIN_BLOCKS } from '../../../api/dashboards';
import { useInfraT } from '../../../i18n/infra';
import { Button, Checkbox, Field, FieldGroup, Input, Modal, Select, Textarea } from '../../ui';
import { checkWidget, emptySelector, SCOPED_BLOCKS, TABLE_COLUMNS } from '../palette/defaults';
import { SelectorBuilder } from '../pickers/SelectorBuilder';
import { GroupSelect, SensorPicker } from '../pickers/SensorPicker';
import { l10n } from '../widgetUtil';
import { forEachCodes, ForEachSettings, useForEachSensor } from './ForEachSettings';

const RANGES: ChartRange[] = ['1h', '6h', '24h', '7d', '30d', '90d'];
const num = (v: string): number | null =>
  v.trim() === '' || Number.isNaN(Number(v)) ? null : Number(v);

export function WidgetSettings({
  widget,
  name,
  variables,
  serverErrors,
  onApply,
  onClose,
}: {
  widget: DashWidget;
  name: string;
  variables: readonly DashVariable[];
  serverErrors?: string[];
  onApply: (w: DashWidget) => void;
  onClose: () => void;
}) {
  const ti = useInfraT();
  const { i18n } = useTranslation();
  const [w, setW] = useState<DashWidget>(widget);
  const [errors, setErrors] = useState<string[]>([]);
  const opt = (k: string) => w.options[k];
  const setOpt = (k: string, v: unknown) =>
    setW((x) => ({ ...x, options: { ...x.options, [k]: v } }));
  const bind = w.bind;
  const sel: DashSelector | null = bind && 'selector' in bind ? bind.selector : null;
  const setSel = (s: DashSelector) => setW((x) => ({ ...x, bind: { selector: s } }));
  const titleText = typeof w.title === 'string' ? w.title : l10n(w.title, i18n.language);

  // [infra-S3] S3-F7: a widget bound to a for_each template sensor shows its copies
  const ts = bind && 'template_sensor' in bind ? bind.template_sensor : null;
  const fe = useForEachSensor(ts);
  const apply = () => {
    const codes = [
      ...(ts && fe.forEach ? [] : checkWidget(w, variables)),
      ...forEachCodes(w, fe.forEach),
    ];
    setErrors(codes);
    if (!codes.length) onApply(w);
  };

  let body: React.ReactNode;
  switch (w.type) {
    case 'value':
    case 'gauge': {
      const v = bind && 'sensor' in bind ? bind.sensor : { sensor_id: 0, channel: null };
      body = (
        <>
          <SensorPicker
            idPrefix="set"
            value={v}
            onChange={(s) => setW((x) => ({ ...x, bind: { sensor: s } }))}
          />
          {w.type === 'value' ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <Checkbox
                label={ti('dash.set.sparkline')}
                checked={opt('sparkline') !== false}
                onChange={(c) => setOpt('sparkline', c)}
              />
              <Field label={ti('dash.set.decimals')}>
                <Select
                  data-testid="set-decimals"
                  value={
                    opt('decimals') === null || opt('decimals') === undefined
                      ? ''
                      : String(opt('decimals'))
                  }
                  onChange={(e) =>
                    setOpt('decimals', e.target.value === '' ? null : Number(e.target.value))
                  }
                >
                  <option value="">{ti('dash.set.decimalsAuto')}</option>
                  {[0, 1, 2, 3, 4, 5, 6].map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </Select>
              </Field>
            </div>
          ) : (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={ti('dash.set.min')}>
                <Input
                  dir="ltr"
                  inputMode="decimal"
                  data-testid="set-min"
                  value={opt('min') === null || opt('min') === undefined ? '' : String(opt('min'))}
                  onChange={(e) => setOpt('min', num(e.target.value))}
                />
              </Field>
              <Field label={ti('dash.set.max')} hint={ti('dash.set.maxHint')}>
                <Input
                  dir="ltr"
                  inputMode="decimal"
                  data-testid="set-max"
                  value={opt('max') === null || opt('max') === undefined ? '' : String(opt('max'))}
                  onChange={(e) => setOpt('max', num(e.target.value))}
                />
              </Field>
            </div>
          )}
        </>
      );
      break;
    }
    case 'text': {
      const md = String(opt('markdown') ?? '');
      body = (
        <Field
          label={ti('dash.set.markdown')}
          hint={ti('dash.set.markdownHint', { used: new TextEncoder().encode(md).length })}
        >
          <Textarea
            dir="auto"
            rows={8}
            data-testid="set-markdown"
            value={md}
            onChange={(e) => setOpt('markdown', e.target.value)}
          />
        </Field>
      );
      break;
    }
    case 'builtin': {
      const b =
        bind && 'builtin' in bind
          ? bind.builtin
          : { block: 'problems' as BuiltinBlock, scope: null };
      body = (
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={ti('dash.set.block')}>
            <Select
              data-testid="set-block"
              value={b.block}
              onChange={(e) => {
                const block = e.target.value as BuiltinBlock;
                setW((x) => ({
                  ...x,
                  bind: { builtin: { block, scope: SCOPED_BLOCKS.has(block) ? b.scope : null } },
                }));
              }}
            >
              {BUILTIN_BLOCKS.map((k) => (
                <option key={k} value={k}>
                  {ti(`dash.block.${k}`)}
                </option>
              ))}
            </Select>
          </Field>
          {SCOPED_BLOCKS.has(b.block) && (
            <Field label={ti('dash.set.blockScope')}>
              <GroupSelect
                testId="set-block-scope"
                value={b.scope?.group_id ?? null}
                noneLabel={ti('dash.set.blockScopeNone')}
                onChange={(id) =>
                  setW((x) => ({
                    ...x,
                    bind: {
                      builtin: { block: b.block, scope: id === null ? null : { group_id: id } },
                    },
                  }))
                }
              />
            </Field>
          )}
        </div>
      );
      break;
    }
    case 'chart': {
      const fixed = !!bind && 'series' in bind;
      const series = bind && 'series' in bind ? bind.series : [];
      body = (
        <>
          <Field label={ti('dash.set.seriesMode')}>
            <Select
              data-testid="set-series-mode"
              value={fixed ? 'fixed' : 'selector'}
              onChange={(e) =>
                setW((x) => ({
                  ...x,
                  bind: e.target.value === 'fixed' ? { series: [] } : { selector: emptySelector() },
                  options: {
                    ...x.options,
                    top: e.target.value === 'fixed' ? null : (x.options.top ?? 5),
                  },
                }))
              }
            >
              <option value="fixed">{ti('dash.set.seriesFixed')}</option>
              <option value="selector">{ti('dash.set.seriesSelector')}</option>
            </Select>
          </Field>
          {fixed ? (
            <FieldGroup label={ti('dash.set.series')}>
              <div className="grid gap-3">
                {series.map((s, i) => (
                  <div
                    key={i}
                    className="grid gap-2 rounded-lg bg-chip p-3"
                    data-testid="series-row"
                  >
                    <SensorPicker
                      idPrefix={`series-${i}`}
                      channelRequired
                      value={s}
                      onChange={(v) =>
                        setW((x) => ({
                          ...x,
                          bind: {
                            series: series.map((o, j) =>
                              j === i ? { sensor_id: v.sensor_id, channel: v.channel ?? '' } : o,
                            ),
                          },
                        }))
                      }
                    />
                    <Button
                      size="sm"
                      variant="ghost"
                      className="justify-self-end"
                      onClick={() =>
                        setW((x) => ({ ...x, bind: { series: series.filter((_, j) => j !== i) } }))
                      }
                    >
                      {ti('dash.set.removeSeries')}
                    </Button>
                  </div>
                ))}
                {series.length < 8 && (
                  <Button
                    size="sm"
                    data-testid="add-series"
                    className="justify-self-start"
                    onClick={() =>
                      setW((x) => ({
                        ...x,
                        bind: { series: [...series, { sensor_id: 0, channel: '' }] },
                      }))
                    }
                  >
                    {ti('dash.set.addSeries')}
                  </Button>
                )}
              </div>
            </FieldGroup>
          ) : (
            <>
              <SelectorBuilder
                value={{ ...(sel ?? emptySelector()), of: 'sensors' }}
                onChange={setSel}
                variables={variables}
                sensorsOnly
                needChannel
              />
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={ti('dash.set.top')}>
                  <Select
                    data-testid="set-top"
                    value={String(opt('top') ?? '')}
                    onChange={(e) => setOpt('top', num(e.target.value))}
                  >
                    <option value="">—</option>
                    {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label={ti('dash.set.order')}>
                  <Select
                    value={String(opt('order') ?? 'desc')}
                    onChange={(e) => setOpt('order', e.target.value)}
                  >
                    <option value="desc">{ti('dash.set.highest')}</option>
                    <option value="asc">{ti('dash.set.lowest')}</option>
                  </Select>
                </Field>
              </div>
            </>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={ti('dash.set.range')}>
              <Select
                data-testid="set-range"
                value={String(opt('range') ?? '24h')}
                onChange={(e) => setOpt('range', e.target.value)}
              >
                {RANGES.map((r) => (
                  <option key={r} value={r}>
                    {ti(`dash.set.ranges.${r}`)}
                  </option>
                ))}
              </Select>
            </Field>
            <Checkbox
              label={ti('dash.set.stacked')}
              checked={opt('stacked') === true}
              onChange={(c) => setOpt('stacked', c)}
            />
          </div>
        </>
      );
      break;
    }
    default: {
      // status_grid, status_list, table, top_n: a selector and the type's options
      const s = sel ?? emptySelector();
      body = (
        <>
          <SelectorBuilder
            value={w.type === 'top_n' ? { ...s, of: 'sensors' } : s}
            onChange={setSel}
            variables={variables}
            sensorsOnly={w.type === 'top_n'}
            needChannel={w.type === 'top_n'}
          />
          {w.type === 'status_grid' && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={ti('dash.set.groupBy')}>
                <Select
                  value={String(opt('group_by') ?? 'none')}
                  onChange={(e) => setOpt('group_by', e.target.value)}
                >
                  <option value="none">{ti('dash.set.groupNone')}</option>
                  <option value="group">{ti('dash.set.groupGroup')}</option>
                  {s.of === 'sensors' && (
                    <option value="device">{ti('dash.set.groupDevice')}</option>
                  )}
                </Select>
              </Field>
              <Checkbox
                label={ti('dash.set.showCounts')}
                checked={opt('show_counts') !== false}
                onChange={(c) => setOpt('show_counts', c)}
              />
            </div>
          )}
          {w.type === 'status_list' && (
            <div className="grid gap-3 sm:grid-cols-3">
              {/* [dash-D1] 2026-12-03: problems only (a new widget) or every item (absent) */}
              <Field label={ti('dash.set.show')}>
                <Select
                  data-testid="set-show"
                  value={opt('show') === 'problems' ? 'problems' : 'all'}
                  onChange={(e) => setOpt('show', e.target.value)}
                >
                  <option value="problems">{ti('dash.set.showProblems')}</option>
                  <option value="all">{ti('dash.set.showAll')}</option>
                </Select>
              </Field>
              <Field label={ti('dash.set.limit')}>
                <Input
                  dir="ltr"
                  type="number"
                  min={1}
                  max={200}
                  value={String(opt('limit') ?? 50)}
                  onChange={(e) =>
                    setOpt('limit', Math.min(200, Math.max(1, Number(e.target.value) || 1)))
                  }
                />
              </Field>
              <Field label={ti('dash.set.sort')}>
                <Select
                  value={String(opt('sort') ?? 'problems_first')}
                  onChange={(e) => setOpt('sort', e.target.value)}
                >
                  <option value="problems_first">{ti('dash.set.sortProblems')}</option>
                  <option value="name">{ti('dash.set.sortName')}</option>
                  <option value="since">{ti('dash.set.sortSince')}</option>
                </Select>
              </Field>
              <Checkbox
                label={ti('dash.set.includeAck')}
                checked={opt('include_acknowledged') !== false}
                onChange={(c) => setOpt('include_acknowledged', c)}
              />
            </div>
          )}
          {w.type === 'table' && (
            <>
              <FieldGroup label={ti('dash.set.columns')}>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  {TABLE_COLUMNS.map((c) => {
                    const cols = (opt('columns') as string[] | undefined) ?? [];
                    return (
                      <Checkbox
                        key={c}
                        label={ti(`dash.w.col.${c}`)}
                        checked={cols.includes(c)}
                        onChange={(on) =>
                          setOpt(
                            'columns',
                            on
                              ? TABLE_COLUMNS.filter((k) => k === c || cols.includes(k))
                              : cols.filter((k) => k !== c),
                          )
                        }
                      />
                    );
                  })}
                </div>
              </FieldGroup>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label={ti('dash.set.pageSize')}>
                  <Select
                    value={String(opt('page_size') ?? 25)}
                    onChange={(e) => setOpt('page_size', Number(e.target.value))}
                  >
                    {[25, 50, 100].map((n) => (
                      <option key={n} value={n}>
                        {n}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label={ti('dash.set.sortCol')}>
                  <Select
                    value={(opt('sort') as { col: string } | undefined)?.col ?? 'status'}
                    onChange={(e) =>
                      setOpt('sort', { ...(opt('sort') as object), col: e.target.value })
                    }
                  >
                    {TABLE_COLUMNS.map((c) => (
                      <option key={c} value={c}>
                        {ti(`dash.w.col.${c}`)}
                      </option>
                    ))}
                  </Select>
                </Field>
                <Field label={ti('dash.set.sortDir')}>
                  <Select
                    value={(opt('sort') as { dir: string } | undefined)?.dir ?? 'desc'}
                    onChange={(e) =>
                      setOpt('sort', {
                        col: 'status',
                        ...(opt('sort') as object),
                        dir: e.target.value,
                      })
                    }
                  >
                    <option value="asc">{ti('dash.set.asc')}</option>
                    <option value="desc">{ti('dash.set.desc')}</option>
                  </Select>
                </Field>
              </div>
            </>
          )}
          {w.type === 'top_n' && (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={ti('dash.set.n')}>
                <Input
                  dir="ltr"
                  type="number"
                  min={1}
                  max={25}
                  value={String(opt('n') ?? 10)}
                  onChange={(e) =>
                    setOpt('n', Math.min(25, Math.max(1, Number(e.target.value) || 1)))
                  }
                />
              </Field>
              <Field label={ti('dash.set.order')}>
                <Select
                  value={String(opt('order') ?? 'desc')}
                  onChange={(e) => setOpt('order', e.target.value)}
                >
                  <option value="desc">{ti('dash.set.highest')}</option>
                  <option value="asc">{ti('dash.set.lowest')}</option>
                </Select>
              </Field>
            </div>
          )}
        </>
      );
    }
  }

  if (ts && fe.forEach) body = <ForEachSettings w={w} name={fe.name} setOpt={setOpt} />;

  const shown = [...new Set([...(serverErrors ?? []), ...errors])];
  return (
    <Modal
      open
      sheet
      title={ti('dash.set.title', { name })}
      onClose={onClose}
      testId="widget-settings"
      footer={
        <>
          <Button onClick={onClose}>{ti('dash.set.cancel')}</Button>
          <Button variant="primary" onClick={apply} data-testid="settings-apply">
            {ti('dash.set.apply')}
          </Button>
        </>
      }
    >
      <div className="grid gap-4">
        {shown.length > 0 && (
          <ul
            role="alert"
            data-testid="settings-errors"
            className="m-0 list-none rounded-lg bg-status-down-soft px-3 py-2 text-[13.5px]"
          >
            {shown.map((c) => (
              <li key={c}>{ti(`dash.code.${c}`, { defaultValue: c })}</li>
            ))}
          </ul>
        )}
        <Field label={ti('dash.set.widgetTitle')} hint={ti('dash.set.widgetTitleHint')}>
          <Input
            dir="auto"
            maxLength={128}
            data-testid="set-title"
            value={titleText}
            onChange={(e) =>
              setW((x) => ({ ...x, title: e.target.value.trim() ? e.target.value : null }))
            }
          />
        </Field>
        {body}
      </div>
    </Modal>
  );
}
