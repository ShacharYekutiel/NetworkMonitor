// [1.10] The cloud map's structure graph: an ECharts `graph` series with fixed positions (the
// layered layout of lib/cloudMap), as the topology map draws its graph (no extra library).
// Node colour = the AWS state's status colour; an edge whose state is `down` is drawn dashed in
// the down colour. Pan and zoom with the mouse / touch.
import { useEffect, useMemo, useRef } from 'react';
import * as echarts from 'echarts/core';
import { GraphChart } from 'echarts/charts';
import { TooltipComponent } from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import { useTranslation } from 'react-i18next';
import type { CloudGraph, CloudGraphNode } from '../../api/typesAwsInventory';
import { useTheme } from '../../hooks/theme';
import { chartTokens } from '../../lib/chartTokens';
import { layoutGraph, shortLabel, stateStatus } from '../../lib/cloudMap';
import { flatTooltip, initChart } from '../../lib/echarts';
import { escapeHtml } from '../../lib/html';

echarts.use([GraphChart, TooltipComponent, CanvasRenderer]);

const SYMBOL: Record<string, { symbol: string; size: number | [number, number] }> = {
  account: { symbol: 'roundRect', size: [46, 30] },
  vpc: { symbol: 'roundRect', size: [40, 26] },
  subnet: { symbol: 'rect', size: [30, 20] },
  igw: { symbol: 'triangle', size: 24 },
  egress_only_igw: { symbol: 'triangle', size: 22 },
  nat_gateway: { symbol: 'triangle', size: 20 },
  tgw: { symbol: 'diamond', size: 30 },
  tgw_attachment: { symbol: 'diamond', size: 16 },
  peering: { symbol: 'diamond', size: 18 },
  instance: { symbol: 'circle', size: 16 },
  eni: { symbol: 'circle', size: 12 },
  internet: { symbol: 'circle', size: 34 },
  external: { symbol: 'pin', size: 26 },
};

type NodeDatum = { id: string };

export function CloudGraphChart({
  graph,
  expanded,
  onNode,
}: {
  graph: CloudGraph;
  /** VPC ids that are expanded (their node gets a ring) */
  expanded: readonly string[];
  onNode: (n: CloudGraphNode) => void;
}) {
  const { t } = useTranslation();
  const { dark } = useTheme();
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const byId = useMemo(() => new Map(graph.nodes.map((n) => [n.id, n])), [graph.nodes]);
  const cb = useRef({ onNode, byId });
  cb.current = { onNode, byId };

  useEffect(() => {
    if (!ref.current) return;
    const c = initChart(ref.current);
    chart.current = c;
    const ro = new ResizeObserver(() => c.resize());
    ro.observe(ref.current);
    c.on('click', (p) => {
      const params = p as { dataType?: string; data?: unknown };
      if (params.dataType !== 'node') return;
      const n = cb.current.byId.get((params.data as NodeDatum).id);
      if (n) cb.current.onNode(n);
    });
    return () => {
      ro.disconnect();
      c.dispose();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    const tk = chartTokens(dark);
    const placed = new Map(layoutGraph(graph.nodes, graph.edges).map((p) => [p.id, p]));
    const typeName = (type: string) => t(`cloud.nodeType.${type}`, { defaultValue: type });
    const data = graph.nodes.map((n) => {
      const p = placed.get(n.id);
      const sym = SYMBOL[n.type] ?? { symbol: 'circle', size: 14 };
      const boundary = n.type === 'internet' || n.type === 'external' || n.type === 'account';
      const colour = boundary ? tk.inkMuted : tk.status[stateStatus(n.state)];
      const vpcOpen = n.type === 'vpc' && expanded.includes(n.id.slice(4));
      const caption =
        n.count != null && n.count > 0
          ? `${shortLabel(n.label)}\n${t('cloud.map.enis', { count: n.count })}`
          : shortLabel(n.label);
      return {
        id: n.id,
        name: n.id,
        x: p?.x ?? 0,
        y: p?.y ?? 0,
        symbol: sym.symbol,
        symbolSize: sym.size,
        itemStyle: {
          color: colour,
          borderColor: vpcOpen ? tk.accent : tk.surface,
          borderWidth: vpcOpen ? 3 : 1,
        },
        label: {
          show: true,
          position: 'bottom',
          formatter: caption,
          color: tk.ink,
          fontSize: 11,
          lineHeight: 14,
        },
        tooltipHtml:
          `<b>${escapeHtml(n.label)}</b><br/>${escapeHtml(typeName(n.type))}` +
          (n.state ? ` · ${escapeHtml(n.state)}` : '') +
          (n.count != null ? `<br/>${escapeHtml(t('cloud.map.enis', { count: n.count }))}` : ''),
      };
    });
    const links = graph.edges.map((e) => ({
      source: e.source,
      target: e.target,
      lineStyle:
        e.state === 'down'
          ? { color: tk.status.down, width: 2, type: 'dashed' as const }
          : { color: tk.borderStrong, width: 1.2, type: 'solid' as const },
    }));
    c.setOption(
      {
        backgroundColor: 'transparent',
        textStyle: { fontFamily: tk.fontSans },
        tooltip: {
          ...flatTooltip(tk),
          trigger: 'item',
          confine: true,
          formatter: (p: { dataType?: string; data?: { tooltipHtml?: string } }) =>
            p.dataType === 'node' ? (p.data?.tooltipHtml ?? '') : '',
        },
        series: [
          {
            type: 'graph',
            layout: 'none',
            roam: true,
            draggable: false,
            data,
            links,
            edgeSymbol: ['none', 'none'],
            emphasis: { focus: 'adjacency', label: { show: true } },
            labelLayout: { hideOverlap: true },
          },
        ],
      },
      { notMerge: true },
    );
  }, [graph, expanded, dark, t]);

  return (
    <div
      ref={ref}
      className="h-[60vh] min-h-[22rem] w-full"
      data-testid="cloud-graph"
      role="img"
      aria-label={t('cloud.map.chartLabel', { count: graph.nodes.length })}
    />
  );
}
