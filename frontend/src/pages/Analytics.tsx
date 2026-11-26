import IncidentBreakdown from "../components/IncidentBreakdown";

export default function Analytics() {
  return (
    <div className="max-w-6xl space-y-6">
      <div>
        <h2 className="text-xl font-semibold text-slate-100">Analytics & Reports</h2>
        <p className="mt-1 text-sm text-slate-400">
          Incident breakdowns by rule type, camera, zone and time, plus coaching backlog, speeding and
          camera activity. The filters apply to every chart unless its subtitle says otherwise.
        </p>
      </div>

      <IncidentBreakdown />
    </div>
  );
}
