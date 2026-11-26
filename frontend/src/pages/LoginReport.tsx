import { useEffect, useState } from "react";
import { LogIn } from "lucide-react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { TOOLTIP_STYLE } from "../components/IncidentBreakdown";
import { api } from "../lib/api";
import type { LoginRecord } from "../types";

interface LoginSummary {
  by_day: { date: string; count: number }[];
  by_user: { username: string; count: number }[];
}

const BAR_COLOR = "#2ACC4A"; // brand green, single series
const MUTED_INK = "#94a3b8";
const GRIDLINE = "#1e293b";

function shortDate(iso: string): string {
  const [, m, d] = iso.split("-");
  return `${Number(d)}/${Number(m)}`;
}

function LoginCharts({ summary }: { summary: LoginSummary }) {
  const userHeight = Math.max(120, summary.by_user.length * 32 + 30);
  return (
    <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
      <div className="dm-card p-5">
        <h3 className="text-sm font-semibold text-slate-100">Logins per day</h3>
        <div className="mt-4 h-56">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={summary.by_day} margin={{ top: 4, right: 4, left: -20, bottom: 0 }}>
              <CartesianGrid vertical={false} stroke={GRIDLINE} />
              <XAxis
                dataKey="date"
                tickFormatter={shortDate}
                tick={{ fontSize: 11, fill: MUTED_INK }}
                axisLine={{ stroke: GRIDLINE }}
                tickLine={false}
                interval={Math.max(0, Math.ceil(summary.by_day.length / 10) - 1)}
              />
              <YAxis allowDecimals={false} tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
              <Tooltip
                {...TOOLTIP_STYLE}
                cursor={{ fill: "rgba(240,120,100,0.08)" }}
                labelFormatter={(v) => new Date(`${v}T00:00`).toLocaleDateString()}
                formatter={(v: any) => [v, "Logins"] as [number, string]}
              />
              <Bar dataKey="count" fill={BAR_COLOR} radius={[4, 4, 0, 0]} maxBarSize={28} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>
      <div className="dm-card p-5">
        <h3 className="text-sm font-semibold text-slate-100">Logins per user</h3>
        <div className="mt-4" style={{ height: userHeight }}>
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={summary.by_user} layout="vertical" margin={{ top: 0, right: 32, left: 4, bottom: 0 }}>
              <CartesianGrid horizontal={false} stroke={GRIDLINE} />
              <XAxis type="number" allowDecimals={false} tick={{ fontSize: 11, fill: MUTED_INK }} axisLine={false} tickLine={false} />
              <YAxis dataKey="username" type="category" width={110} tick={{ fontSize: 12, fill: MUTED_INK }} axisLine={false} tickLine={false} />
              <Tooltip
                {...TOOLTIP_STYLE}
                cursor={{ fill: "rgba(240,120,100,0.08)" }}
                formatter={(v: any) => [v, "Logins"] as [number, string]}
              />
              <Bar
                dataKey="count"
                fill={BAR_COLOR}
                radius={[0, 4, 4, 0]}
                maxBarSize={22}
                isAnimationActive={false}
                label={{ position: "right", fontSize: 11, fill: "#cbd5e1" }}
              />
            </BarChart>
          </ResponsiveContainer>
        </div>
      </div>
    </div>
  );
}

export default function LoginReport() {
  const [records, setRecords] = useState<LoginRecord[]>([]);
  const [usernames, setUsernames] = useState<string[]>([]);
  const [username, setUsername] = useState("");
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<LoginSummary | null>(null);

  useEffect(() => {
    api.get<string[]>("/api/reports/logins/usernames").then((res) => setUsernames(res.data), () => {});
  }, []);

  useEffect(() => {
    setLoading(true);
    setError(null);
    const params = {
      username: username || undefined,
      date_from: dateFrom || undefined,
      date_to: dateTo || undefined,
    };
    api
      .get<LoginRecord[]>("/api/reports/logins", { params })
      .then((res) => setRecords(res.data))
      .catch((err) => setError(err?.response?.data?.detail ?? "Failed to load the login report"))
      .finally(() => setLoading(false));
    api.get<LoginSummary>("/api/reports/logins/summary", { params }).then((res) => setSummary(res.data), () => setSummary(null));
  }, [username, dateFrom, dateTo]);

  return (
    <div>
      <h2 className="text-xl font-semibold text-slate-100">Login Report</h2>
      <p className="mt-1 text-sm text-slate-400">Who logged in, and when. Newest first.</p>

      <div className="mt-4 flex flex-wrap items-end gap-3">
        <label className="text-sm">
          <span className="dm-label">User</span>
          <select
            className="dm-input !w-auto"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
          >
            <option value="">All users</option>
            {usernames.map((u) => (
              <option key={u} value={u}>{u}</option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <span className="dm-label">From</span>
          <input type="date" className="dm-input !w-auto" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} />
        </label>
        <label className="text-sm">
          <span className="dm-label">To</span>
          <input type="date" className="dm-input !w-auto" value={dateTo} onChange={(e) => setDateTo(e.target.value)} />
        </label>
        {!loading && !error && (
          <span className="pb-2 text-sm text-slate-500">
            {records.length} login{records.length === 1 ? "" : "s"}
          </span>
        )}
      </div>

      {summary && summary.by_user.length > 0 && <LoginCharts summary={summary} />}

      <div className="dm-card mt-4">
        {loading ? (
          <div className="p-6 text-sm text-slate-400">Loading logins...</div>
        ) : error ? (
          <div className="p-6 text-sm text-red-400">{error}</div>
        ) : records.length === 0 ? (
          <div className="flex items-center gap-2 p-6 text-sm text-slate-400">
            <LogIn className="h-4 w-4" /> No logins recorded for this filter.
          </div>
        ) : (
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-slate-800 text-left text-slate-500">
                <th className="px-4 py-3 font-medium">Date &amp; time</th>
                <th className="px-4 py-3 font-medium">User</th>
                <th className="px-4 py-3 font-medium">IP address</th>
              </tr>
            </thead>
            <tbody>
              {records.map((r) => (
                <tr key={r.id} className="border-b border-slate-800/60 last:border-0">
                  <td className="px-4 py-3 text-slate-300">{new Date(r.logged_in_at).toLocaleString()}</td>
                  <td className="px-4 py-3 font-medium text-slate-100">{r.username}</td>
                  <td className="px-4 py-3 text-slate-400">{r.ip_address ?? "-"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}
