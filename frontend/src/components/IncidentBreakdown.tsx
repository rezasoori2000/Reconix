import { useEffect, useMemo, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api } from "../lib/api";
import { CameraFilterSelect } from "../pages/CoachingWorkbench";
import type { Camera, RuleTypeCount, StackedBreakdownRow } from "../types";

// Categorical hues in a fixed order, one per rule type, so a rule keeps its
// colour whatever the filters (dark steps validated against the card surface:
// lightness, chroma, CVD and contrast all pass).
export const RULE_TYPES = [
  { key: "exclusion", label: "Exclusion zone", color: "#3987e5" },
  { key: "speeding", label: "Speeding", color: "#d95926" },
  { key: "missing_ppe", label: "Missing PPE", color: "#199e70" },
  { key: "separation_breach", label: "Separation breach", color: "#c98500" },
  { key: "failed_to_stop", label: "Failed to stop", color: "#d55181" },
] as const;
const OTHER_COLOR = "#64748b";
export const ruleColor = (key: string) => RULE_TYPES.find((r) => r.key === key)?.color ?? OTHER_COLOR;

export const CARD_SURFACE = "#1b1f31"; // slice/segment gap colour (dm-card on ground)
export const TOOLTIP_STYLE = {
  contentStyle: { background: "#0f172a", border: "1px solid #1e293b", borderRadius: 8 },
  labelStyle: { color: "#e2e8f0" },
  itemStyle: { color: "#e2e8f0" },
};

export interface BreakdownFilters {
  date_from?: string;
  date_to?: string;
  camera_id?: number;
  rule_type?: string;
}

function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function BreakdownCard({ title, subtitle, children }: { title: string; subtitle?: string; children: React.ReactNode }) {
  return (
    <div className="dm-card p-5">
      <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
      {subtitle && <p className="mt-0.5 text-xs text-slate-500">{subtitle}</p>}
      <div className="mt-4">{children}</div>
    </div>
  );
}

interface DonutItem {
  key: string;
  label: string;
  count: number;
  color: string;
}

/** Donut + a legend table (name, count, share, total) that doubles as the data view. */
function Donut({ items }: { items: DonutItem[] | null }) {
  const total = (items ?? []).reduce((s, d) => s + d.count, 0);
  const pct = (n: number) => (total ? Math.round((n / total) * 100) : 0);
  const data = items ?? [];

  return items === null ? (
    <p className="text-sm text-slate-400">Loading...</p>
  ) : total === 0 ? (
    <p className="text-sm text-slate-400">No incidents in this range.</p>
  ) : (
        <div className="flex flex-col items-center gap-6 sm:flex-row">
          <div className="h-60 w-60 shrink-0">
            <ResponsiveContainer width="100%" height="100%">
              <PieChart>
                <Pie
                  data={data}
                  dataKey="count"
                  nameKey="label"
                  innerRadius="45%"
                  outerRadius="95%"
                  stroke={CARD_SURFACE}
                  strokeWidth={2}
                  isAnimationActive={false}
                >
                  {data.map((d) => (
                    <Cell key={d.key} fill={d.color} />
                  ))}
                </Pie>
                <Tooltip
                  {...TOOLTIP_STYLE}
                  formatter={(v: any, name: any) => [`${v} (${pct(Number(v))}%)`, name] as [string, string]}
                />
              </PieChart>
            </ResponsiveContainer>
          </div>
          {/* Legend doubles as the data table: name, count, share. */}
          <table className="w-full text-sm">
            <tbody>
              {data.map((d) => (
                <tr key={d.key} className="border-b border-slate-800/60 last:border-0">
                  <td className="py-1.5 pr-2">
                    <span className="flex items-center gap-2 text-slate-200">
                      <span className="h-3 w-3 shrink-0 rounded-sm" style={{ background: d.color }} />
                      {d.label}
                    </span>
                  </td>
                  <td className="py-1.5 pr-2 text-right tabular-nums text-slate-200">{d.count}</td>
                  <td className="py-1.5 text-right tabular-nums text-slate-400">{pct(d.count)}%</td>
                </tr>
              ))}
              <tr>
                <td className="pt-2 text-slate-400">Total</td>
                <td className="pt-2 pr-2 text-right font-medium tabular-nums text-slate-100">{total}</td>
                <td />
              </tr>
            </tbody>
          </table>
        </div>
  );
}

function RuleTypePie({ filters }: { filters: BreakdownFilters }) {
  const [data, setData] = useState<RuleTypeCount[] | null>(null);

  useEffect(() => {
    const { rule_type: _ignored, ...params } = filters; // the pie *is* the rule split
    api.get<RuleTypeCount[]>("/api/analytics/incidents-by-rule-type", { params }).then((r) => setData(r.data));
  }, [filters]);

  return (
    <BreakdownCard title="Incidents by rule type" subtitle="Share of incidents per rule (rule-type filter not applied)">
      <Donut
        items={data && data.map((d) => ({ key: d.rule_type, label: d.label, count: d.count, color: ruleColor(d.rule_type) }))}
      />
    </BreakdownCard>
  );
}

// Same meaning as the Coaching Workbench status pills (amber / green / grey).
// Amber-green is just under the CVD target, so the labelled table and slice
// gaps carry identity too; grey is a deliberate neutral for "done and old".
const STATUS_COLORS: Record<string, string> = { to_review: "#d97706", coached: "#059669", archived: "#94a3b8" };

function CoachingStatusPie({ filters }: { filters: BreakdownFilters }) {
  const [data, setData] = useState<{ key: string; label: string; count: number }[] | null>(null);

  useEffect(() => {
    api.get("/api/analytics/coaching-status", { params: filters }).then((r) => setData(r.data));
  }, [filters]);

  return (
    <BreakdownCard title="Coaching status" subtitle="To Review, Coached and Archived">
      <Donut items={data && data.map((d) => ({ ...d, color: STATUS_COLORS[d.key] ?? OTHER_COLOR }))} />
    </BreakdownCard>
  );
}

const MUTED_INK = "#94a3b8";
const GRIDLINE = "#1e293b";

/** Rule types that occur in `rows`, in the fixed palette order (unknown types last, grey). */
function seriesFor(rows: StackedBreakdownRow[]): { key: string; label: string; color: string }[] {
  const present = new Set(rows.flatMap((r) => Object.keys(r.counts)));
  return [
    ...RULE_TYPES.filter((r) => present.has(r.key)),
    ...[...present]
      .filter((k) => !RULE_TYPES.some((r) => r.key === k))
      .map((k) => ({ key: k, label: k.replace(/_/g, " "), color: OTHER_COLOR })),
  ];
}

/** One bar per row, each split into rule-type segments: horizontal bars by
 *  default, or vertical columns (`columns`) for time-like rows. */
function StackedRuleBars({ rows, columns = false }: { rows: StackedBreakdownRow[]; columns?: boolean }) {
  const series = seriesFor(rows);
  // Every series key on every row (0 if absent) so the end-of-bar total always renders.
  const data = rows.map((r) => ({
    name: r.name,
    total: r.total,
    ...Object.fromEntries(series.map((s) => [s.key, r.counts[s.key] ?? 0])),
  }));

  return (
    <>
      <div className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-300">
        {series.map((s) => (
          <span key={s.key} className="flex items-center gap-1.5">
            <span className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
            {s.label}
          </span>
        ))}
      </div>
      <div style={{ height: columns ? 260 : Math.max(120, rows.length * 36 + 30) }}>
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={data}
            layout={columns ? "horizontal" : "vertical"}
            margin={columns ? { top: 16, right: 4, left: -20, bottom: 0 } : { top: 0, right: 40, left: 4, bottom: 0 }}
          >
            {columns ? (
              <>
                <CartesianGrid vertical={false} stroke={GRIDLINE} />
                <XAxis
                  dataKey="name"
                  tick={{ fontSize: 11, fill: MUTED_INK }}
                  axisLine={{ stroke: GRIDLINE }}
                  tickLine={false}
                  interval={Math.max(0, Math.ceil(rows.length / 12) - 1)}
                />
                <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
              </>
            ) : (
              <>
                <CartesianGrid horizontal={false} stroke={GRIDLINE} />
                <XAxis type="number" allowDecimals={false} tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
                <YAxis
                  dataKey="name"
                  type="category"
                  width={140}
                  tick={{ fontSize: 12, fill: MUTED_INK }}
                  tickFormatter={(v: string) => (v.length > 22 ? v.slice(0, 21) + "…" : v)}
                  axisLine={false}
                  tickLine={false}
                />
              </>
            )}
            <Tooltip
              {...TOOLTIP_STYLE}
              cursor={{ fill: "rgba(240,120,100,0.08)" }}
              labelFormatter={(name, payload) => `${name} — ${payload?.[0]?.payload?.total ?? 0} incidents`}
            />
            {series.map((s, i) => (
              <Bar
                key={s.key}
                dataKey={s.key}
                name={s.label}
                stackId="rules"
                fill={s.color}
                stroke={CARD_SURFACE}
                strokeWidth={2}
                maxBarSize={columns ? 40 : 24}
                isAnimationActive={false}
                // Total at the end of each bar (last segment only); on columns only
                // when there are few enough not to collide.
                label={
                  i === series.length - 1 && (!columns || rows.length <= 31)
                    ? (props: any) => {
                        const total = data[props.index]?.total;
                        if (!total) return <g />;
                        return columns ? (
                          <text x={props.x + props.width / 2} y={props.y - 5} textAnchor="middle" fontSize={10} fill="#cbd5e1">
                            {total}
                          </text>
                        ) : (
                          <text x={props.x + props.width + 6} y={props.y + props.height / 2} dy={4} fontSize={11} fill="#cbd5e1">
                            {total}
                          </text>
                        );
                      }
                    : undefined
                }
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

function CameraBars({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    const { camera_id: _ignored, ...params } = filters; // one bar per camera
    api.get<StackedBreakdownRow[]>("/api/analytics/incidents-by-camera", { params }).then((r) => setRows(r.data));
  }, [filters]);

  return (
    <BreakdownCard title="Incidents by camera" subtitle="Split by rule type (camera filter not applied)">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-slate-400">No incidents in this range.</p>
      ) : (
        <StackedRuleBars rows={rows} />
      )}
    </BreakdownCard>
  );
}

function OverTimeBars({ filters }: { filters: BreakdownFilters }) {
  const [granularity, setGranularity] = useState<"day" | "week" | "month">("day");
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    api
      .get<StackedBreakdownRow[]>("/api/analytics/incidents-over-time", { params: { ...filters, granularity } })
      .then((r) => setRows(r.data));
  }, [filters, granularity]);

  return (
    <BreakdownCard title="Incidents over time" subtitle="Split by rule type">
      <div className="mb-3 flex gap-1">
        {(["day", "week", "month"] as const).map((g) => (
          <button
            key={g}
            type="button"
            onClick={() => setGranularity(g)}
            className={g === granularity ? "dm-pill border-brand/40 bg-brand/15 text-brand" : "dm-pill-slate"}
          >
            By {g}
          </button>
        ))}
      </div>
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.every((r) => r.total === 0) ? (
        <p className="text-sm text-slate-400">No incidents in this range.</p>
      ) : (
        <StackedRuleBars rows={rows} columns />
      )}
    </BreakdownCard>
  );
}

function HourOfDayBars({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    api.get<StackedBreakdownRow[]>("/api/analytics/incidents-by-hour", { params: filters }).then((r) => setRows(r.data));
  }, [filters]);

  return (
    <BreakdownCard title="Hour of day" subtitle="When incidents happen (00 = midnight to 1am), split by rule type">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.every((r) => r.total === 0) ? (
        <p className="text-sm text-slate-400">No incidents in this range.</p>
      ) : (
        <StackedRuleBars rows={rows} columns />
      )}
    </BreakdownCard>
  );
}

function AssigneeBars({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    const params = { camera_id: filters.camera_id, rule_type: filters.rule_type }; // backlog: any date
    api.get<StackedBreakdownRow[]>("/api/analytics/open-by-assignee", { params }).then((r) => setRows(r.data));
  }, [filters.camera_id, filters.rule_type]);

  return (
    <BreakdownCard title="Open incidents per assignee" subtitle="All To Review items, whatever their date (date range not applied)">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-slate-400">Nothing waiting for review.</p>
      ) : (
        <StackedRuleBars rows={rows} />
      )}
    </BreakdownCard>
  );
}

function BacklogAgeBars({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    const params = { camera_id: filters.camera_id, rule_type: filters.rule_type }; // backlog: any date
    api.get<StackedBreakdownRow[]>("/api/analytics/backlog-age", { params }).then((r) => setRows(r.data));
  }, [filters.camera_id, filters.rule_type]);

  return (
    <BreakdownCard title="Backlog age" subtitle="To Review items by time since the incident (date range not applied)">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.every((r) => r.total === 0) ? (
        <p className="text-sm text-slate-400">Nothing waiting for review.</p>
      ) : (
        <StackedRuleBars rows={rows} columns />
      )}
    </BreakdownCard>
  );
}

interface SpeedingReport {
  over_limit: { key: string; name: string; count: number }[];
  by_camera: {
    camera_id: number | null;
    name: string;
    count: number;
    max_speed_kmh: number;
    limit_at_max_kmh: number;
    avg_over_kmh: number;
  }[];
}

function SpeedingCard({ filters }: { filters: BreakdownFilters }) {
  const [data, setData] = useState<SpeedingReport | null>(null);

  useEffect(() => {
    const { rule_type: _ignored, ...params } = filters; // speeding only
    api.get<SpeedingReport>("/api/analytics/speeding", { params }).then((r) => setData(r.data));
  }, [filters]);

  const total = data?.over_limit.reduce((s, b) => s + b.count, 0) ?? 0;

  return (
    <BreakdownCard title="Speeding" subtitle="How far over the limit, and the top speed per camera (speeding incidents only)">
      {data === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : total === 0 ? (
        <p className="text-sm text-slate-400">No speeding incidents in this range.</p>
      ) : (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
          <div>
            <div className="mb-2 text-xs text-slate-400">Incidents by km/h over the limit</div>
            <div className="h-56">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={data.over_limit} margin={{ top: 16, right: 4, left: -20, bottom: 0 }}>
                  <CartesianGrid vertical={false} stroke={GRIDLINE} />
                  <XAxis dataKey="name" tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={{ stroke: GRIDLINE }} tickLine={false} />
                  <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
                  <Tooltip
                    {...TOOLTIP_STYLE}
                    cursor={{ fill: "rgba(240,120,100,0.08)" }}
                    formatter={(v: any) => [v, "Speeding incidents"] as [number, string]}
                    labelFormatter={(name) => `${name} over the limit`}
                  />
                  <Bar
                    dataKey="count"
                    fill={ruleColor("speeding")}
                    radius={[4, 4, 0, 0]}
                    maxBarSize={56}
                    isAnimationActive={false}
                    label={{ position: "top", fontSize: 11, fill: "#cbd5e1" }}
                  />
                </BarChart>
              </ResponsiveContainer>
            </div>
          </div>
          <div>
            <div className="mb-2 text-xs text-slate-400">Top speed per camera</div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-slate-800 text-left text-xs text-slate-500">
                  <th className="py-2 pr-2 font-medium">Camera</th>
                  <th className="py-2 pr-2 text-right font-medium">Top speed</th>
                  <th className="py-2 pr-2 text-right font-medium">Limit</th>
                  <th className="py-2 pr-2 text-right font-medium">Avg over</th>
                  <th className="py-2 text-right font-medium">Incidents</th>
                </tr>
              </thead>
              <tbody>
                {data.by_camera.map((c) => (
                  <tr key={c.camera_id ?? "none"} className="border-b border-slate-800/60 last:border-0">
                    <td className="py-1.5 pr-2 text-slate-200">{c.name}</td>
                    <td className="py-1.5 pr-2 text-right font-medium tabular-nums text-slate-100">{c.max_speed_kmh} km/h</td>
                    <td className="py-1.5 pr-2 text-right tabular-nums text-slate-400">{c.limit_at_max_kmh} km/h</td>
                    <td className="py-1.5 pr-2 text-right tabular-nums text-slate-300">+{c.avg_over_kmh}</td>
                    <td className="py-1.5 text-right tabular-nums text-slate-300">{c.count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </BreakdownCard>
  );
}

interface ActivityRow {
  camera_id: number;
  name: string;
  activity_minutes: { people: number; vehicles: number; forklifts: number };
  total_minutes: number;
  incidents: number;
  per_100_minutes: number | null;
}

// Validated as their own set on the dark surface; deliberately not the
// rule-type hues, which mean something else on this page.
const ACTIVITY_SERIES = [
  { key: "people", label: "People", color: "#9085e9" },
  { key: "vehicles", label: "Vehicles", color: "#008300" },
  { key: "forklifts", label: "Forklifts / tugs", color: "#e66767" },
] as const;
const RATE_COLOR = "#2ACC4A"; // brand green, single series

function ActivityCard({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<ActivityRow[] | null>(null);

  useEffect(() => {
    const { camera_id: _ignored, ...params } = filters; // compares cameras
    api.get<ActivityRow[]>("/api/analytics/activity-vs-incidents", { params }).then((r) => setRows(r.data));
  }, [filters]);

  const data = (rows ?? []).map((r) => ({ ...r, ...r.activity_minutes, rate: r.per_100_minutes ?? 0 }));
  const height = Math.max(120, data.length * 36 + 30);
  const yAxis = (
    <YAxis
      dataKey="name"
      type="category"
      width={140}
      tick={{ fontSize: 12, fill: MUTED_INK }}
      tickFormatter={(v: string) => (v.length > 22 ? v.slice(0, 21) + "…" : v)}
      axisLine={false}
      tickLine={false}
    />
  );

  return (
    <BreakdownCard
      title="Activity vs incidents, per camera"
      subtitle="Traffic each camera sees next to its incident rate. Busy with few incidents is better than quiet with many. (Camera filter not applied.)"
    >
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-slate-400">No activity or incidents in this range.</p>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
            <div>
              <div className="mb-2 text-xs text-slate-400">Activity: approx. minutes objects were in view</div>
              <div style={{ height }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data} layout="vertical" margin={{ top: 0, right: 48, left: 4, bottom: 0 }}>
                    <CartesianGrid horizontal={false} stroke={GRIDLINE} />
                    <XAxis type="number" tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
                    {yAxis}
                    <Tooltip
                      {...TOOLTIP_STYLE}
                      cursor={{ fill: "rgba(240,120,100,0.08)" }}
                      formatter={(v: any, name: any) => [`${v} min`, name] as [string, string]}
                    />
                    {ACTIVITY_SERIES.map((s, i) => (
                      <Bar
                        key={s.key}
                        dataKey={s.key}
                        name={s.label}
                        stackId="activity"
                        fill={s.color}
                        stroke={CARD_SURFACE}
                        strokeWidth={2}
                        maxBarSize={24}
                        isAnimationActive={false}
                        label={
                          i === ACTIVITY_SERIES.length - 1
                            ? (props: any) => (
                                <text x={props.x + props.width + 6} y={props.y + props.height / 2} dy={4} fontSize={11} fill="#cbd5e1">
                                  {Math.round(data[props.index]?.total_minutes ?? 0)}
                                </text>
                              )
                            : undefined
                        }
                      />
                    ))}
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
            <div>
              <div className="mb-2 text-xs text-slate-400">Incidents per 100 activity-minutes (incident count)</div>
              <div style={{ height }}>
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={data} layout="vertical" margin={{ top: 0, right: 64, left: 4, bottom: 0 }}>
                    <CartesianGrid horizontal={false} stroke={GRIDLINE} />
                    <XAxis type="number" tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
                    {yAxis}
                    <Tooltip
                      {...TOOLTIP_STYLE}
                      cursor={{ fill: "rgba(240,120,100,0.08)" }}
                      formatter={(_v: any, _n: any, item: any) =>
                        [
                          item.payload.per_100_minutes === null
                            ? `${item.payload.incidents} incidents, no activity recorded`
                            : `${item.payload.per_100_minutes} per 100 min (${item.payload.incidents} incidents)`,
                          "Incident rate",
                        ] as [string, string]
                      }
                    />
                    <Bar
                      dataKey="rate"
                      fill={RATE_COLOR}
                      radius={[0, 4, 4, 0]}
                      maxBarSize={24}
                      isAnimationActive={false}
                      label={(props: any) => {
                        const r = data[props.index];
                        return (
                          <text x={props.x + props.width + 6} y={props.y + props.height / 2} dy={4} fontSize={11} fill="#cbd5e1">
                            {r?.per_100_minutes === null ? "–" : r?.per_100_minutes} ({r?.incidents})
                          </text>
                        );
                      }}
                    />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          </div>
          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-300">
            {ACTIVITY_SERIES.map((s) => (
              <span key={s.key} className="flex items-center gap-1.5">
                <span className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
                {s.label}
              </span>
            ))}
            <span className="text-slate-500">
              Activity counts each tracked object once per processed frame, so it measures time in view, not
              distinct people or vehicles.
            </span>
          </div>
        </>
      )}
    </BreakdownCard>
  );
}

/** Every camera against every rule type; cells shaded by count (one hue, darker = fewer). */
function CameraRuleGrid({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    // The grid's columns *are* the rule types, so that filter isn't applied.
    const { rule_type: _r, camera_id: _c, ...params } = filters;
    api.get<StackedBreakdownRow[]>("/api/analytics/incidents-by-camera", { params }).then((r) => setRows(r.data));
  }, [filters.date_from, filters.date_to]); // eslint-disable-line react-hooks/exhaustive-deps

  const shown = (rows ?? []).filter((r) => filters.camera_id === undefined || r.key === filters.camera_id);
  const series = seriesFor(shown);
  const max = Math.max(1, ...shown.flatMap((r) => Object.values(r.counts)));

  return (
    <BreakdownCard title="Camera × rule type" subtitle="Incidents per camera and rule; stronger colour = more (rule-type filter not applied)">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : shown.length === 0 ? (
        <p className="text-sm text-slate-400">No incidents in this range.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full border-separate border-spacing-0.5 text-sm">
            <thead>
              <tr className="text-left text-xs text-slate-400">
                <th className="px-3 py-2 font-medium">Camera</th>
                {series.map((s) => (
                  <th key={s.key} className="px-3 py-2 text-right font-medium">
                    <span className="inline-flex items-center gap-1.5">
                      <span className="h-2.5 w-2.5 rounded-sm" style={{ background: s.color }} />
                      {s.label}
                    </span>
                  </th>
                ))}
                <th className="px-3 py-2 text-right font-medium">Total</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.key}>
                  <td className="px-3 py-2 text-slate-200">{r.name}</td>
                  {series.map((s) => {
                    const n = r.counts[s.key] ?? 0;
                    const strength = n / max;
                    return (
                      <td
                        key={s.key}
                        title={`${r.name} · ${s.label}: ${n}`}
                        className={`rounded px-3 py-2 text-right tabular-nums ${
                          n === 0 ? "text-slate-600" : strength > 0.5 ? "text-white" : "text-slate-100"
                        }`}
                        style={n ? { background: `rgba(57, 135, 229, ${0.15 + 0.75 * strength})` } : undefined}
                      >
                        {n || "–"}
                      </td>
                    );
                  })}
                  <td className="px-3 py-2 text-right font-medium tabular-nums text-slate-100">{r.total}</td>
                </tr>
              ))}
              <tr className="text-slate-400">
                <td className="px-3 pt-3">Total</td>
                {series.map((s) => (
                  <td key={s.key} className="px-3 pt-3 text-right tabular-nums">
                    {shown.reduce((sum, r) => sum + (r.counts[s.key] ?? 0), 0)}
                  </td>
                ))}
                <td className="px-3 pt-3 text-right font-medium tabular-nums text-slate-100">
                  {shown.reduce((sum, r) => sum + r.total, 0)}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      )}
    </BreakdownCard>
  );
}

function ZoneBars({ filters }: { filters: BreakdownFilters }) {
  const [rows, setRows] = useState<StackedBreakdownRow[] | null>(null);

  useEffect(() => {
    api.get<StackedBreakdownRow[]>("/api/analytics/top-zones", { params: filters }).then((r) => setRows(r.data));
  }, [filters]);

  return (
    <BreakdownCard title="Top zones" subtitle="The 10 zones with the most incidents, split by rule type">
      {rows === null ? (
        <p className="text-sm text-slate-400">Loading...</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-slate-400">No incidents in this range.</p>
      ) : (
        <StackedRuleBars rows={rows} />
      )}
    </BreakdownCard>
  );
}

export default function IncidentBreakdown() {
  const [cameras, setCameras] = useState<Camera[]>([]);
  const [dateFrom, setDateFrom] = useState(isoDaysAgo(30));
  const [dateTo, setDateTo] = useState(isoDaysAgo(0));
  const [cameraId, setCameraId] = useState<number | "all">("all");
  const [ruleType, setRuleType] = useState("");

  useEffect(() => {
    api.get<Camera[]>("/api/cameras").then((res) => setCameras(res.data));
  }, []);

  const filters = useMemo<BreakdownFilters>(
    () => ({
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
      camera_id: cameraId === "all" ? undefined : cameraId,
      rule_type: ruleType || undefined,
    }),
    [dateFrom, dateTo, cameraId, ruleType]
  );

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <h3 className="mr-auto text-base font-semibold text-slate-100">Incident breakdown</h3>
        <label className="text-sm">
          <span className="dm-label">From</span>
          <input type="date" className="dm-input !w-auto !py-1.5" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label className="text-sm">
          <span className="dm-label">To</span>
          <input type="date" className="dm-input !w-auto !py-1.5" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
        <CameraFilterSelect cameras={cameras} value={cameraId} onChange={setCameraId} />
        <select
          aria-label="Filter by rule type"
          className="dm-input !w-auto !px-2 !py-1.5 text-sm"
          value={ruleType}
          onChange={(e) => setRuleType(e.target.value)}
        >
          <option value="">All rule types</option>
          {RULE_TYPES.map((r) => (
            <option key={r.key} value={r.key}>{r.label}</option>
          ))}
        </select>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        <RuleTypePie filters={filters} />
        <CameraBars filters={filters} />
        <div className="lg:col-span-2">
          <OverTimeBars filters={filters} />
        </div>
        <div className="lg:col-span-2">
          <CameraRuleGrid filters={filters} />
        </div>
        <div className="lg:col-span-2">
          <ZoneBars filters={filters} />
        </div>
        <div className="lg:col-span-2">
          <HourOfDayBars filters={filters} />
        </div>
        <div className="lg:col-span-2">
          <SpeedingCard filters={filters} />
        </div>
        <div className="lg:col-span-2">
          <ActivityCard filters={filters} />
        </div>
        <CoachingStatusPie filters={filters} />
        <AssigneeBars filters={filters} />
        <BacklogAgeBars filters={filters} />
      </div>
    </section>
  );
}
