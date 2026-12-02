// [dash-D1] `chart` widget: lines of the chosen series over the range (ECharts, the existing chart
// theme and tokens). The time axis runs left to right in both languages (existing convention);
// on a phone the legend goes below.
import { useEffect, useRef } from 'react';
import * as echarts from 'echarts/core';
import { LineChart } from 'echarts/charts';
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { ChartPayload, DashWidget } from '../../../api/dashboards';
import { useTheme } from '../../../hooks/theme';
import { useInfraT } from '../../../i18n/infra';
import { chartTokens, type ChartTokens } from '../../../lib/chartTokens';
import { flatTooltip, initChart } from '../../../lib/echarts';
import { escapeHtml } from '../../../lib/html';
import { formatValue } from '../../../lib/format';

echarts.use([LineChart, GridComponent, TooltipComponent, LegendComponent, CanvasRenderer]);

export function seriesName(s: ChartPayload['series'][number]): string {
  return `${s.device_name} · ${s.sensor_name}${s.channel ? ` (${s.channel})` : ''}`;
}

/** The ECharts option of a chart widget (pure, unit-tested). */
export function chartOption(
  data: ChartPayload,
  tk: ChartTokens,
  o: { stacked: boolean; phone: boolean; locale: string },
) {
  const palette = [tk.chart1, tk.chart2, tk.chart3, tk.chart4];
  const unit = data.series[0]?.unit ?? '';
  const mono = { fontFamily: tk.fontMono, fontSize: 10.5 };
  return {
    animation: false,
    textStyle: { color: tk.inkSubtle, fontFamily: tk.fontSans },
    grid: {
      left: 8,
      right: 12,
      top: o.phone ? 12 : 30,
      bottom: o.phone ? 44 : 8,
      containLabel: true,
    },
    legend: {
      type: 'scroll',
      [o.phone ? 'bottom' : 'top']: 0,
      icon: 'roundRect',
      itemWidth: 12,
      itemHeight: 3,
      textStyle: { color: tk.inkMuted, fontSize: 12 },
    },
    tooltip: {
      trigger: 'axis',
      ...flatTooltip(tk),
      formatter: (params: unknown) => {
        const ps = params as {
          axisValue: number;
          seriesIndex: number;
          value: [number, number | null];
        }[];
        if (!ps.length) return '';
        const when = escapeHtml(new Date(ps[0].axisValue).toLocaleString(o.locale));
        const lines = ps.map((p) => {
          const s = data.series[p.seriesIndex];
          return `${escapeHtml(seriesName(s))}: <b>${escapeHtml(formatValue(p.value[1], s.unit))}</b>`;
        });
        return `<div dir="ltr">${when}<br/>${lines.join('<br/>')}</div>`;
      },
    },
    xAxis: {
      type: 'time',
      min: Date.parse(data.from),
      max: Date.parse(data.to),
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: {
        color: tk.inkSubtle,
        ...mono,
        hideOverlap: true,
        // day boundaries show a date ("4/11"), never a bare day number (as HistoryChart)
        formatter: {
          year: '{yyyy}',
          month: '{d}/{M}',
          day: '{d}/{M}',
          hour: '{HH}:{mm}',
          minute: '{HH}:{mm}',
          second: '{HH}:{mm}:{ss}',
          millisecond: '{HH}:{mm}:{ss}',
          none: '{d}/{M} {HH}:{mm}',
        },
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: 'value',
      splitNumber: 3,
      axisLabel: { color: tk.inkSubtle, ...mono, formatter: (v: number) => formatValue(v, unit) },
      splitLine: { lineStyle: { color: tk.chartGrid } },
    },
    series: data.series.map((s, i) => ({
      name: seriesName(s),
      type: 'line',
      symbol: 'none',
      connectNulls: false,
      stack: o.stacked ? 'all' : undefined,
      areaStyle: o.stacked ? { opacity: 0.12 } : undefined,
      lineStyle: { width: 2, type: i >= palette.length ? 'dashed' : 'solid' },
      itemStyle: { color: palette[i % palette.length] },
      data: s.points.map(([t, v]) => [Date.parse(t), v]),
    })),
  };
}

export function ChartWidget({
  widget,
  data,
  phone,
}: {
  widget: DashWidget;
  data: ChartPayload;
  phone?: boolean;
}) {
  const ti = useInfraT();
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const { dark } = useTheme();
  const empty = !data.series.some((s) => s.points.some((p) => p[1] !== null));

  useEffect(() => {
    if (!ref.current || empty) return;
    const c = initChart(ref.current);
    chart.current = c;
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(() => c.resize()) : null;
    ro?.observe(ref.current);
    return () => {
      ro?.disconnect();
      c.dispose();
      chart.current = null;
    };
  }, [empty]);

  useEffect(() => {
    chart.current?.setOption(
      chartOption(data, chartTokens(dark), {
        stacked: widget.options.stacked === true,
        phone: !!phone,
        locale: document.documentElement.lang === 'he' ? 'he-IL' : 'en-GB',
      }),
      true,
    );
  }, [data, dark, phone, widget.options.stacked]);

  if (empty) return <p className="m-0 text-sm text-ink-muted">{ti('dash.w.noData')}</p>;
  return (
    <div className="flex h-full min-h-[160px] flex-col" data-testid="chart-widget">
      <div
        ref={ref}
        dir="ltr"
        role="img"
        aria-label={data.series.map(seriesName).join(', ')}
        className="min-h-[140px] w-full flex-1"
      />
      {data.series.some((s) => s.downsampled) && (
        <p className="m-0 text-[12px] text-ink-subtle">{ti('dash.w.downsampled')}</p>
      )}
    </div>
  );
}
