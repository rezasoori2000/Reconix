import { useEffect, useState, type FormEvent } from "react";
import { Loader2, Save } from "lucide-react";
import { api } from "../lib/api";
import type { DetectionSettings, DetectionSettingsUpdatePayload } from "../types";

interface FormState {
  person_confidence: string;
  car_confidence: string;
  truck_confidence: string;
  forklift_confidence: string;
  person_min_aspect_ratio: string;
  suppress_stationary_vehicles: boolean;
  suppress_stationary_vehicles_in_exclusion_zones: boolean;
  static_vehicle_confirm_seconds: string;
  static_vehicle_min_overlap: string;
  heavy_model_interval_frames: string;
  detection_downscale: string;
  detector_imgsz: string;
  confirmation_min_observations: string;
  confirmation_window_frames: string;
  hivis_yellow_sensitivity: string;
  hivis_orange_sensitivity: string;
  hivis_purple_sensitivity: string;
  hivis_min_pixels: string;
  ppe_min_failed_checks: string;
  ignore_person_shadows: boolean;
  accept_reflective_stripes: boolean;
  hivis_stripe_sensitivity: string;
  separation_ignore_obstructed: boolean;
  archive_coached_after_days: string;
  delete_archived_after_days: string;
}

// Mirrors the backend model's column defaults (models.DetectionSettings).
const CONFIRMATION_DEFAULTS = { min_observations: 3, window_frames: 6 };
const HIVIS_DEFAULTS = {
  hivis_yellow_sensitivity: "0.8",
  hivis_orange_sensitivity: "0.33",
  hivis_purple_sensitivity: "0.33",
  hivis_min_pixels: "5",
  ppe_min_failed_checks: "4",
  accept_reflective_stripes: true,
  hivis_stripe_sensitivity: "0.5",
};

function toFormState(s: DetectionSettings): FormState {
  return {
    person_confidence: String(s.person_confidence),
    car_confidence: String(s.car_confidence),
    truck_confidence: String(s.truck_confidence),
    forklift_confidence: String(s.forklift_confidence),
    person_min_aspect_ratio: String(s.person_min_aspect_ratio),
    suppress_stationary_vehicles: s.suppress_stationary_vehicles,
    suppress_stationary_vehicles_in_exclusion_zones: s.suppress_stationary_vehicles_in_exclusion_zones,
    static_vehicle_confirm_seconds: String(s.static_vehicle_confirm_seconds),
    static_vehicle_min_overlap: String(s.static_vehicle_min_overlap),
    heavy_model_interval_frames: String(s.heavy_model_interval_frames),
    detection_downscale: String(s.detection_downscale),
    detector_imgsz: String(s.detector_imgsz),
    confirmation_min_observations: String(s.confirmation_min_observations),
    confirmation_window_frames: String(s.confirmation_window_frames),
    hivis_yellow_sensitivity: String(s.hivis_yellow_sensitivity),
    hivis_orange_sensitivity: String(s.hivis_orange_sensitivity),
    hivis_purple_sensitivity: String(s.hivis_purple_sensitivity),
    hivis_min_pixels: String(s.hivis_min_pixels),
    ppe_min_failed_checks: String(s.ppe_min_failed_checks),
    ignore_person_shadows: s.ignore_person_shadows,
    accept_reflective_stripes: s.accept_reflective_stripes,
    hivis_stripe_sensitivity: String(s.hivis_stripe_sensitivity),
    separation_ignore_obstructed: s.separation_ignore_obstructed,
    archive_coached_after_days: String(s.archive_coached_after_days),
    delete_archived_after_days: String(s.delete_archived_after_days),
  };
}

function toPayload(f: FormState): DetectionSettingsUpdatePayload {
  return {
    person_confidence: Number(f.person_confidence),
    car_confidence: Number(f.car_confidence),
    truck_confidence: Number(f.truck_confidence),
    forklift_confidence: Number(f.forklift_confidence),
    person_min_aspect_ratio: Number(f.person_min_aspect_ratio),
    suppress_stationary_vehicles: f.suppress_stationary_vehicles,
    suppress_stationary_vehicles_in_exclusion_zones: f.suppress_stationary_vehicles_in_exclusion_zones,
    static_vehicle_confirm_seconds: Number(f.static_vehicle_confirm_seconds),
    static_vehicle_min_overlap: Number(f.static_vehicle_min_overlap),
    heavy_model_interval_frames: Math.max(1, Math.round(Number(f.heavy_model_interval_frames))),
    detection_downscale: Number(f.detection_downscale),
    detector_imgsz: Number(f.detector_imgsz),
    confirmation_min_observations: Math.max(1, Math.round(Number(f.confirmation_min_observations))),
    confirmation_window_frames: Math.max(1, Math.round(Number(f.confirmation_window_frames))),
    hivis_yellow_sensitivity: Number(f.hivis_yellow_sensitivity),
    hivis_orange_sensitivity: Number(f.hivis_orange_sensitivity),
    hivis_purple_sensitivity: Number(f.hivis_purple_sensitivity),
    hivis_min_pixels: Math.max(1, Math.round(Number(f.hivis_min_pixels))),
    ppe_min_failed_checks: Math.max(1, Math.round(Number(f.ppe_min_failed_checks))),
    ignore_person_shadows: f.ignore_person_shadows,
    accept_reflective_stripes: f.accept_reflective_stripes,
    hivis_stripe_sensitivity: Number(f.hivis_stripe_sensitivity),
    separation_ignore_obstructed: f.separation_ignore_obstructed,
    archive_coached_after_days: Math.max(0, Math.round(Number(f.archive_coached_after_days))),
    delete_archived_after_days: Math.max(0, Math.round(Number(f.delete_archived_after_days))),
  };
}

function ConfidenceField({
  label, value, onChange, min = "0.01",
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  min?: string;
}) {
  return (
    <label className="text-sm">
      <span className="dm-label">{label}</span>
      <input
        type="number"
        min={min}
        max="1"
        step="0.01"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        className="dm-input"
      />
    </label>
  );
}

export default function DetectionSettingsPage() {
  const [form, setForm] = useState<FormState | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    api.get<DetectionSettings>("/api/detection-settings").then((res) => {
      setForm(toFormState(res.data));
      setLoading(false);
    });
  }, []);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!form) return;
    setError(null);
    setSaved(false);
    if (Number(form.confirmation_min_observations) > Number(form.confirmation_window_frames)) {
      setError("Minimum confirmations can't be greater than the sliding window size.");
      return;
    }
    const deleteDays = Number(form.delete_archived_after_days);
    if (deleteDays > 0 && deleteDays <= Number(form.archive_coached_after_days)) {
      setError("Delete archived after must be 0 (never) or more days than Archive coached after.");
      return;
    }
    setSaving(true);
    try {
      const res = await api.put<DetectionSettings>("/api/detection-settings", toPayload(form));
      setForm(toFormState(res.data));
      setSaved(true);
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(typeof detail === "string" ? detail : "Failed to save detection settings");
    } finally {
      setSaving(false);
    }
  }

  if (loading || !form) {
    return <div className="p-6 text-sm text-slate-400">Loading detection settings...</div>;
  }

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h2 className="text-xl font-semibold text-slate-100">Detection Settings</h2>
        <p className="mt-1 text-sm text-slate-400">
          Global tuning knobs for the detection pipeline, applied to every camera. Saving
          restarts all camera workers so the new values take effect immediately.
        </p>
      </div>

      <form onSubmit={handleSubmit} className="space-y-6">
        <section className="dm-card space-y-4 p-5">
          <h3 className="text-sm font-semibold text-slate-100">Confidence thresholds</h3>
          <p className="text-xs text-slate-500">
            Minimum detection confidence (0-1) required to keep a box, per object type. Raise
            a class's threshold if it's showing false positives; lower it if real objects of
            that type are being missed.
          </p>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <ConfidenceField
              label="Human"
              value={form.person_confidence}
              onChange={(v) => setForm((f) => f && { ...f, person_confidence: v })}
            />
            <ConfidenceField
              label="Car"
              value={form.car_confidence}
              onChange={(v) => setForm((f) => f && { ...f, car_confidence: v })}
            />
            <ConfidenceField
              label="Truck"
              value={form.truck_confidence}
              onChange={(v) => setForm((f) => f && { ...f, truck_confidence: v })}
            />
            <ConfidenceField
              label="Forklift"
              value={form.forklift_confidence}
              onChange={(v) => setForm((f) => f && { ...f, forklift_confidence: v })}
            />
          </div>
        </section>

        <section className="dm-card space-y-4 p-5">
          <h3 className="text-sm font-semibold text-slate-100">Stationary vehicle suppression</h3>
          <p className="text-xs text-slate-500">
            A large flat-sided static object (a shipping container, a trailer body parked
            against a building) can look like a car/truck/forklift to the detector. If it
            never moves for the confirmation time below, it's treated as background
            structure instead of a real vehicle.
          </p>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input
              type="checkbox"
              checked={form.suppress_stationary_vehicles}
              onChange={(e) =>
                setForm((f) => f && { ...f, suppress_stationary_vehicles: e.target.checked })
              }
              className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-brand"
            />
            Don't detect stationary car / truck / forklift
          </label>
          <label
            className={`ml-6 flex items-center gap-2 text-sm ${
              form.suppress_stationary_vehicles ? "text-slate-300" : "text-slate-600"
            }`}
          >
            <input
              type="checkbox"
              disabled={!form.suppress_stationary_vehicles}
              checked={form.suppress_stationary_vehicles_in_exclusion_zones}
              onChange={(e) =>
                setForm(
                  (f) => f && { ...f, suppress_stationary_vehicles_in_exclusion_zones: e.target.checked }
                )
              }
              className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-brand disabled:opacity-50"
            />
            Also suppress inside Exclusion Zones
          </label>
          {form.suppress_stationary_vehicles && !form.suppress_stationary_vehicles_in_exclusion_zones && (
            <p className="ml-6 text-xs text-slate-500">
              A vehicle parked inside an exclusion zone will keep alerting for as long as
              it's there, even once confirmed stationary. It's only suppressed elsewhere.
            </p>
          )}
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-2">
            <label className="text-sm">
              <span className="dm-label">Confirmation time (seconds)</span>
              <input
                type="number"
                min="1"
                step="1"
                value={form.static_vehicle_confirm_seconds}
                onChange={(e) =>
                  setForm((f) => f && { ...f, static_vehicle_confirm_seconds: e.target.value })
                }
                className="dm-input"
              />
            </label>
            <label className="text-sm">
              <span className="dm-label">Box overlap threshold</span>
              <input
                type="number"
                min="0.01"
                max="1"
                step="0.05"
                value={form.static_vehicle_min_overlap}
                onChange={(e) =>
                  setForm((f) => f && { ...f, static_vehicle_min_overlap: e.target.value })
                }
                className="dm-input"
              />
            </label>
          </div>
        </section>

        <section className="dm-card space-y-4 p-5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-100">Incident confirmation</h3>
            <button
              type="button"
              className="text-xs text-brand hover:underline"
              onClick={() =>
                setForm(
                  (f) =>
                    f && {
                      ...f,
                      confirmation_min_observations: String(CONFIRMATION_DEFAULTS.min_observations),
                      confirmation_window_frames: String(CONFIRMATION_DEFAULTS.window_frames),
                    }
                )
              }
            >
              Reset to defaults
            </button>
          </div>
          <p className="text-xs text-slate-500">
            A detection must be seen in at least N of the last M processed frames, for the same
            tracked object, before it's saved as an incident. Higher values mean fewer false/
            transient alerts (a person momentarily turning away from the camera, a one-frame
            tracker glitch), but logging is delayed slightly until the count is reached. Applies
            to every rule type (exclusion, speeding, missing PPE, pedestrian/vehicle separation).
          </p>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-sm">
              <span className="dm-label">Minimum confirmations (N)</span>
              <input
                type="number"
                min="1"
                max="30"
                step="1"
                value={form.confirmation_min_observations}
                onChange={(e) =>
                  setForm((f) => f && { ...f, confirmation_min_observations: e.target.value })
                }
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                N. Set to 1 to save on first sighting (old behavior). Range 1-30.
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Sliding window (frames)</span>
              <input
                type="number"
                min="1"
                max="60"
                step="1"
                value={form.confirmation_window_frames}
                onChange={(e) =>
                  setForm((f) => f && { ...f, confirmation_window_frames: e.target.value })
                }
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                M. Must be &gt;= N. Range 1-60.
              </span>
            </label>
          </div>
        </section>

        <section className="dm-card space-y-4 p-5">
          <div className="flex items-center justify-between">
            <h3 className="text-sm font-semibold text-slate-100">Hi-vis (PPE) detection</h3>
            <button
              type="button"
              className="text-xs text-brand hover:underline"
              onClick={() => setForm((f) => f && { ...f, ...HIVIS_DEFAULTS })}
            >
              Reset to defaults
            </button>
          </div>
          <p className="text-xs text-slate-500">
            A person passes the PPE check if enough pixels on them are a hi-vis colour. Sensitivity
            (0-1) per colour: higher counts paler / duller shades as hi-vis. Raise a colour if
            people in that colour of vest are flagged as missing PPE. Orange and purple start
            low on purpose, since skin, faces and brown shoes share those hues; raising them
            too far means people without a vest pass. Each missing-PPE event shows the pixel
            counts it found (Coaching Workbench) to help pick a value.
          </p>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            <ConfidenceField
              label="Yellow / lime sensitivity"
              min="0"
              value={form.hivis_yellow_sensitivity}
              onChange={(v) => setForm((f) => f && { ...f, hivis_yellow_sensitivity: v })}
            />
            <ConfidenceField
              label="Orange / red sensitivity"
              min="0"
              value={form.hivis_orange_sensitivity}
              onChange={(v) => setForm((f) => f && { ...f, hivis_orange_sensitivity: v })}
            />
            <ConfidenceField
              label="Purple / pink sensitivity"
              min="0"
              value={form.hivis_purple_sensitivity}
              onChange={(v) => setForm((f) => f && { ...f, hivis_purple_sensitivity: v })}
            />
          </div>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input
              type="checkbox"
              checked={form.accept_reflective_stripes}
              onChange={(e) => setForm((f) => f && { ...f, accept_reflective_stripes: e.target.checked })}
              className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-brand"
            />
            Accept reflective stripes as hi-vis
          </label>
          <div className={`ml-6 grid grid-cols-2 gap-3 sm:grid-cols-3 ${form.accept_reflective_stripes ? "" : "opacity-50"}`}>
            <ConfidenceField
              label="Stripe sensitivity"
              min="0"
              value={form.hivis_stripe_sensitivity}
              onChange={(v) => setForm((f) => f && { ...f, hivis_stripe_sensitivity: v })}
            />
            <p className="col-span-1 self-end text-xs text-slate-500 sm:col-span-2">
              A dark jacket with white/silver reflective tape passes. Higher = less tape needed
              (0.5 = tape on 5% of the torso). Too high and white prints or logos on dark
              clothing start to pass.
            </p>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-sm">
              <span className="dm-label">Hi-vis pixels needed</span>
              <input
                type="number"
                min="1"
                step="1"
                value={form.hivis_min_pixels}
                onChange={(e) => setForm((f) => f && { ...f, hivis_min_pixels: e.target.value })}
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Lower = a smaller patch of colour is enough (distant people are only ~20-60 px tall).
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Failed checks before alert</span>
              <input
                type="number"
                min="1"
                step="1"
                value={form.ppe_min_failed_checks}
                onChange={(e) => setForm((f) => f && { ...f, ppe_min_failed_checks: e.target.value })}
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Separate PPE checks (one every heavy-model-throttle frames) that must all fail in a
                row. Any passing check clears the person. Higher = fewer false alerts, slower to
                flag. 1 = old behaviour.
              </span>
            </label>
          </div>
        </section>

        <section className="dm-card space-y-4 p-5">
          <h3 className="text-sm font-semibold text-slate-100">Other tuning</h3>
          <p className="text-xs text-slate-500">
            A few more knobs worth experimenting with if you're chasing better accuracy or
            performance.
          </p>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input
              type="checkbox"
              checked={form.ignore_person_shadows}
              onChange={(e) => setForm((f) => f && { ...f, ignore_person_shadows: e.target.checked })}
              className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-brand"
            />
            Ignore human shadows
          </label>
          <p className="-mt-2 ml-6 text-xs text-slate-500">
            Drops a "person" detection touching another person when it's just darker floor -- their
            shadow -- so it can't raise missing-PPE, exclusion or separation alerts.
          </p>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            <input
              type="checkbox"
              checked={form.separation_ignore_obstructed}
              onChange={(e) =>
                setForm((f) => f && { ...f, separation_ignore_obstructed: e.target.checked })
              }
              className="h-4 w-4 rounded border-slate-600 bg-slate-800 text-brand"
            />
            Detect obstructions as accepted separation
          </label>
          <p className="-mt-2 ml-6 text-xs text-slate-500">
            Skips a person/forklift separation alert when items (pallets, boxes, bins) visibly
            cover the floor between them. Automatic, but anything between the camera and the pair
            also hides that floor and can wrongly cancel a real alert -- for fixed racking or
            storage, draw a "Barrier / obstruction" zone in Zone Studio instead.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-sm">
              <span className="dm-label">Detection resolution</span>
              <select
                value={form.detector_imgsz}
                onChange={(e) => setForm((f) => f && { ...f, detector_imgsz: e.target.value })}
                className="dm-input"
              >
                {[...new Set([320, 480, 640, 800, 960, 1280, 1600, 1920, Number(form.detector_imgsz)])]
                  .sort((a, b) => a - b)
                  .map((px) => (
                    <option key={px} value={px}>
                      {px} px{px === 960 ? " (default)" : ""}
                    </option>
                  ))}
              </select>
              <span className="mt-1 block text-xs text-slate-500">
                Input size for the main person/vehicle detector. Higher = better at small/distant
                people but uses more GPU; lower = faster. Doesn't affect zones or the live view.
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Min person height/width ratio</span>
              <input
                type="number"
                min="0"
                step="0.1"
                value={form.person_min_aspect_ratio}
                onChange={(e) =>
                  setForm((f) => f && { ...f, person_min_aspect_ratio: e.target.value })
                }
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Drops "person" boxes that aren't tall enough to plausibly be a human (e.g. bins).
                Set to 0 to disable.
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Heavy model throttle (frames)</span>
              <input
                type="number"
                min="1"
                step="1"
                value={form.heavy_model_interval_frames}
                onChange={(e) =>
                  setForm((f) => f && { ...f, heavy_model_interval_frames: e.target.value })
                }
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Forklift/PPE models only re-run every Nth frame. Higher = better
                performance, slower to react to a forklift entering frame.
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Forklift detection downscale</span>
              <input
                type="number"
                min="0.1"
                max="1"
                step="0.05"
                value={form.detection_downscale}
                onChange={(e) => setForm((f) => f && { ...f, detection_downscale: e.target.value })}
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Shrinks the frame handed to the forklift model only. Lower = faster,
                may miss distant/small equipment.
              </span>
            </label>
          </div>
        </section>

        <section className="dm-card space-y-4 p-5">
          <h3 className="text-sm font-semibold text-slate-100">Incident retention</h3>
          <p className="text-xs text-slate-500">
            Checked every hour. Both are counted in days from the incident&apos;s own date/time.
            Archived incidents are in the Coaching Workbench&apos;s Archived tab and still found by
            Incident Search. Changing only these doesn&apos;t restart the cameras.
          </p>
          <div className="grid grid-cols-2 gap-3">
            <label className="text-sm">
              <span className="dm-label">Archive coached after (days)</span>
              <input
                type="number"
                min="0"
                max="3650"
                step="1"
                value={form.archive_coached_after_days}
                onChange={(e) => setForm((f) => f && { ...f, archive_coached_after_days: e.target.value })}
                className="dm-input"
              />
              <span className="mt-1 block text-xs text-slate-500">
                Coached incidents move to Archived. 0 = never archive.
              </span>
            </label>
            <label className="text-sm">
              <span className="dm-label">Delete archived after (days)</span>
              <input
                type="number"
                min="0"
                max="3650"
                step="1"
                value={form.delete_archived_after_days}
                onChange={(e) => setForm((f) => f && { ...f, delete_archived_after_days: e.target.value })}
                className="dm-input"
              />
              <span className="mt-1 block text-xs font-bold text-red-500">
                Permanently deletes archived incidents (snapshot, comments and their Analytics
                counts) -- this can&apos;t be undone. 0 = never delete. Must be more than the
                archive days.
              </span>
            </label>
          </div>
        </section>

        {error && <p className="text-sm text-red-400">{error}</p>}
        {saved && !error && <p className="text-sm text-emerald-400">Saved -- cameras restarting.</p>}

        <button type="submit" disabled={saving} className="dm-btn-primary">
          {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
          Save Settings
        </button>
      </form>
    </div>
  );
}
