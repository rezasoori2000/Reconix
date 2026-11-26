import { useEffect, useState } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import {
  AlertOctagon,
  Aperture,
  BarChart3,
  Camera,
  Flame,
  GraduationCap,
  ListChecks,
  LogIn,
  LogOut,
  Ruler,
  Search,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  UserCheck,
  UserCog,
  Users,
  Video,
} from "lucide-react";
import { useConnectionStatus } from "../hooks/useConnectionStatus";
import { useAuth } from "../hooks/useAuth";
import { api } from "../lib/api";

const NAV_ITEMS = [
  { to: "/", label: "Live Monitor", icon: Video },
  { to: "/admin/cameras", label: "Cameras", icon: Camera },
  { to: "/admin/zone-types", label: "Zone Types", icon: ListChecks },
  { to: "/admin/zones", label: "Zone Studio", icon: ShieldAlert },
  { to: "/admin/calibration", label: "Calibration Tool", icon: Ruler },
  { to: "/admin/fisheye", label: "Fisheye Setup", icon: Aperture },
  { to: "/coaching", label: "Coaching Workbench", icon: GraduationCap },
  { to: "/incidents/search", label: "Incident Search", icon: Search },
  { to: "/heatmap/usage", label: "Usage Heatmap", icon: Flame },
  { to: "/heatmap/violations", label: "Violations Heatmap", icon: AlertOctagon },
];

const REPORT_ITEMS = [
  { to: "/analytics", label: "Analytics & Reports", icon: BarChart3 },
  { to: "/reports/logins", label: "Login Report", icon: LogIn },
];

const ADMIN_ITEMS = [
  { to: "/admin/users", label: "User Management", icon: Users },
  { to: "/admin/roles", label: "Role Management", icon: ShieldCheck },
  { to: "/admin/detection-settings", label: "Detection Settings", icon: SlidersHorizontal },
];

function StatusBadge({ label, connected }: { label: string; connected: boolean }) {
  return (
    <span className={connected ? "dm-pill-emerald" : "dm-pill-red"}>
      <span className={`h-1.5 w-1.5 rounded-full ${connected ? "bg-emerald-400" : "bg-red-400"}`} />
      {label}: {connected ? "Online" : "Offline"}
    </span>
  );
}

function BrandMark() {
  const [logoFailed, setLogoFailed] = useState(false);

  if (logoFailed) {
    return (
      <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-lg bg-brand/15">
        <ShieldAlert className="h-5 w-5 text-brand" />
      </div>
    );
  }

  return (
    <img
      // "grey icon + white wordmark" variant -- the brand guide's priority-2 logo
      // treatment for a standard dark background (Brand Guide p.5).
      src="/brand/reconix-logo.png"
      alt="Reconix"
      className="h-6 w-auto flex-shrink-0 object-contain"
      onError={() => setLogoFailed(true)}
    />
  );
}

export default function Layout() {
  const { apiOnline, wsConnected } = useConnectionStatus();
  const { user, role, logout } = useAuth();
  const location = useLocation();
  const isAdmin = role?.is_system ?? false;
  const navigate = useNavigate();
  const canCoach = isAdmin || (role?.pages.includes("/coaching") ?? false);
  const [assignedCount, setAssignedCount] = useState(0);

  // Checked once per login (Layout mounts after login / page reload).
  useEffect(() => {
    if (!canCoach) return;
    api
      .get<{ count: number }>("/api/events/assigned-to-me/count")
      .then((res) => setAssignedCount(res.data.count), () => {});
  }, [canCoach]);

  const canSee = (item: { to: string }) => isAdmin || role?.pages.includes(item.to);
  const visibleNavItems = NAV_ITEMS.filter(canSee);
  const visibleReportItems = REPORT_ITEMS.filter(canSee);
  const allItems = [...visibleNavItems, ...visibleReportItems, ...(isAdmin ? ADMIN_ITEMS : [])];
  const current = allItems.find((item) =>
    item.to === "/" ? location.pathname === "/" : location.pathname.startsWith(item.to)
  );

  return (
    <div className="flex h-screen w-screen bg-ground text-slate-100">
      <aside className="flex w-60 flex-shrink-0 flex-col border-r border-white/10 bg-ground">
        <div className="flex h-14 items-center gap-2.5 px-4 border-b border-white/10">
          <BrandMark />
          <div className="h-5 w-px bg-white/15" />
          <div className="font-display text-sm font-semibold leading-tight text-slate-200">
            Security Monitor
          </div>
        </div>
        <nav className="flex-1 space-y-1 p-3">
          {visibleNavItems.map(({ to, label, icon: Icon }) => (
            <NavLink
              key={to}
              to={to}
              end={to === "/"}
              className={({ isActive }) =>
                `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  isActive
                    ? "bg-brand/15 text-brand ring-1 ring-inset ring-brand/30"
                    : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
                }`
              }
            >
              <Icon className="h-4 w-4" />
              {label}
            </NavLink>
          ))}

          {visibleReportItems.length > 0 && (
            <>
              <div className="px-3 pt-4 pb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">
                Reports
              </div>
              {visibleReportItems.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  className={({ isActive }) =>
                    `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                      isActive
                        ? "bg-brand/15 text-brand ring-1 ring-inset ring-brand/30"
                        : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
                    }`
                  }
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </NavLink>
              ))}
            </>
          )}

          {isAdmin && (
            <>
              <div className="px-3 pt-4 pb-1 text-xs font-semibold uppercase tracking-wide text-slate-500">
                Admin
              </div>
              {ADMIN_ITEMS.map(({ to, label, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  className={({ isActive }) =>
                    `flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                      isActive
                        ? "bg-brand/15 text-brand ring-1 ring-inset ring-brand/30"
                        : "text-slate-400 hover:bg-white/5 hover:text-slate-100"
                    }`
                  }
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </NavLink>
              ))}
            </>
          )}
        </nav>

        <div className="border-t border-white/10 p-3">
          <div className="flex items-center justify-between rounded-lg px-3 py-2 text-sm">
            <div className="flex items-center gap-2 text-slate-300">
              <UserCog className="h-4 w-4 text-slate-500" />
              <div className="leading-tight">
                <div className="font-medium">{user?.username}</div>
                <div className="text-xs text-slate-500">{role?.name}</div>
              </div>
            </div>
            <button
              onClick={logout}
              title="Sign out"
              className="text-slate-500 hover:text-brand"
            >
              <LogOut className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="flex h-14 flex-shrink-0 items-center justify-between border-b border-white/10 bg-ground px-6">
          <div className="flex items-center gap-1.5 text-sm">
            <span className="text-slate-500">Security Monitor</span>
            <span className="text-slate-600">/</span>
            <span className="font-display text-base font-semibold text-slate-100">
              {current?.label ?? "Dashboard"}
            </span>
          </div>
          <div className="flex items-center gap-2">
            {assignedCount > 0 && (
              <button
                onClick={() => {
                  setAssignedCount(0);
                  navigate("/coaching");
                }}
                className="dm-btn-primary !px-3 !py-1 text-xs"
                title="Open the Coaching Workbench"
              >
                <UserCheck className="h-3.5 w-3.5" />
                {assignedCount} assigned to you
              </button>
            )}
            <StatusBadge label="API" connected={apiOnline} />
            <StatusBadge label="WS" connected={wsConnected} />
          </div>
        </header>

        <main className="flex-1 overflow-auto bg-ground p-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
