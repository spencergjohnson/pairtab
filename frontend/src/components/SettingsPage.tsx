import { type FormEvent, useCallback, useEffect, useState } from "react";
import { getSettings, putSettings, RECORD_KNOBS, type RecordKnob, type SettingsPayload } from "../api";
import { validIdleSeconds } from "../settingsForm";
import { THEME_PREFERENCES, useTheme } from "../useTheme";

type IdleKey = "PAIRTAB_POOL_IDLE_SECONDS" | "PAIRTAB_POOL_AGENT_IDLE_SECONDS";
type FormState = Record<IdleKey, string>;
const DEFAULT_FORM: FormState = { PAIRTAB_POOL_IDLE_SECONDS: "300", PAIRTAB_POOL_AGENT_IDLE_SECONDS: "30" };

const IDLE_FIELDS: Array<{ key: IdleKey; label: string; help: string }> = [
  {
    key: "PAIRTAB_POOL_IDLE_SECONDS",
    label: "Idle timeout — people",
    help: "Released browsers on human or unlabeled profiles are stopped after this long idle. 0 keeps them running.",
  },
  {
    key: "PAIRTAB_POOL_AGENT_IDLE_SECONDS",
    label: "Idle timeout — agents",
    help: "Same, for agent-labeled profiles. 0 keeps them running.",
  },
];

function formFromSettings(s: SettingsPayload): FormState {
  return {
    PAIRTAB_POOL_IDLE_SECONDS: String(s.PAIRTAB_POOL_IDLE_SECONDS ?? DEFAULT_FORM.PAIRTAB_POOL_IDLE_SECONDS),
    PAIRTAB_POOL_AGENT_IDLE_SECONDS: String(s.PAIRTAB_POOL_AGENT_IDLE_SECONDS ?? DEFAULT_FORM.PAIRTAB_POOL_AGENT_IDLE_SECONDS),
  };
}

function StatusRow({ label, value, warn = false }: { label: string; value: string; warn?: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-4 py-2 border-t border-border/60 first:border-t-0">
      <dt className="text-sm text-slate-400">{label}</dt>
      <dd className={`text-sm font-mono text-right break-all ${warn ? "text-warn" : "text-slate-200"}`}>{value}</dd>
    </div>
  );
}

const RECORD_KNOB_INFO: Record<RecordKnob, { label: string; help: string }> = {
  PAIRTAB_RECORD_SCREENSHOTS: {
    label: "Screenshots",
    help: "A screenshot of what's on screen for each page. Taken by Chrome; the page can't detect it.",
  },
  PAIRTAB_RECORD_FULLPAGE: {
    label: "Full-page screenshots",
    help: "The whole page, top to bottom, for every page load. Taken live by the browser, which briefly resizes the page to capture it.",
  },
};

function RecordingKnobs({
  settings,
  disabled,
  onChange,
}: {
  settings: SettingsPayload | null;
  disabled: boolean;
  onChange: (key: RecordKnob, on: boolean) => void;
}) {
  return (
    <section className="space-y-2" aria-labelledby="settings-recording">
      <h2 id="settings-recording" className="section-title">Recording</h2>
      <div className="surface divide-y divide-border">
        {RECORD_KNOBS.map((key) => {
          const info = RECORD_KNOB_INFO[key];
          const on = settings?.[key] ?? true;
          return (
            <label key={key} className="flex items-start gap-3 p-4 cursor-pointer">
              <input
                type="checkbox"
                className="mt-1 shrink-0"
                checked={on}
                disabled={disabled}
                onChange={(e) => onChange(key, e.target.checked)}
              />
              <span className="min-w-0 space-y-0.5">
                <span className="block text-sm font-medium text-slate-200">{info.label}</span>
                <span className="block text-xs text-slate-500">
                  {info.help}
                </span>
              </span>
            </label>
          );
        })}
      </div>
      <p className="text-xs text-slate-500">
        Changes apply to the next page captured. Network traffic is always
        recorded, by a MITM proxy in each browser container.
      </p>
    </section>
  );
}

export default function SettingsPage() {
  const { preference, setTheme } = useTheme();
  const [settings, setSettings] = useState<SettingsPayload | null>(null);
  const [form, setForm] = useState<FormState>(DEFAULT_FORM);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const applySettings = useCallback((s: SettingsPayload) => {
    setSettings(s);
    setForm(formFromSettings(s));
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      applySettings(await getSettings());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [applySettings]);

  useEffect(() => {
    void load();
  }, [load]);

  async function save(update: Parameters<typeof putSettings>[0], okNote: string) {
    setSaving(true);
    try {
      applySettings(await putSettings(update));
      setNote(okNote);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  function onSave(e: FormEvent) {
    e.preventDefault();
    setError("");
    setNote("");
    const idle = form.PAIRTAB_POOL_IDLE_SECONDS.trim();
    const agentIdle = form.PAIRTAB_POOL_AGENT_IDLE_SECONDS.trim();
    if (!validIdleSeconds(idle) || !validIdleSeconds(agentIdle)) {
      setError("Idle timeouts must be whole seconds (0 disables).");
      return;
    }
    void save(
      { PAIRTAB_POOL_IDLE_SECONDS: idle, PAIRTAB_POOL_AGENT_IDLE_SECONDS: agentIdle },
      "Saved — applies immediately.",
    );
  }

  function onKnob(key: RecordKnob, on: boolean) {
    setError("");
    setNote("");
    void save({ [key]: on }, `${RECORD_KNOB_INFO[key].label} ${on ? "on" : "off"}.`);
  }

  return (
    <div className="px-6 py-5 max-w-3xl mx-auto space-y-6">
      <div>
        <h1 className="page-title">Settings</h1>
        <p className="text-sm text-slate-400">Appearance · Browser pool · Host</p>
      </div>

      <section className="space-y-2" aria-labelledby="settings-appearance">
        <h2 id="settings-appearance" className="section-title">Appearance</h2>
        <div className="surface p-4 flex flex-wrap items-center gap-3">
          <span className="text-sm text-slate-400 mr-1">Theme</span>
          <div className="seg" role="group" aria-label="Theme">
            {THEME_PREFERENCES.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                className={preference === id ? "seg-item seg-item-on" : "seg-item"}
                aria-pressed={preference === id}
                onClick={() => setTheme(id)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
      </section>

      {error && <div className="banner-bad">{error}</div>}
      {note && <div className="banner-ok">{note}</div>}

      <form onSubmit={onSave} className="space-y-2" aria-labelledby="settings-pool">
        <h2 id="settings-pool" className="section-title">Browser pool</h2>
        <div className="surface p-4 space-y-4">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            {IDLE_FIELDS.map(({ key, label, help }) => (
              <label key={key} className="block space-y-1 min-w-0">
                <span className="text-sm font-medium text-slate-200">{label}</span>
                <span className="flex items-center gap-2">
                  <input
                    className="input-chrome w-28 px-2 py-1.5"
                    value={form[key]}
                    onChange={(e) => setForm((f) => ({ ...f, [key]: e.target.value }))}
                    autoComplete="off"
                    inputMode="numeric"
                    disabled={loading}
                  />
                  <span className="text-sm text-slate-400">seconds</span>
                </span>
                <span className="block text-xs text-slate-500">{help}</span>
              </label>
            ))}
          </div>
          <div className="flex items-center gap-3">
            <button type="submit" className="btn-chrome" disabled={saving || loading}>
              {saving ? "Saving…" : "Save"}
            </button>
            <button type="button" className="btn-ghost" disabled={loading || saving} onClick={() => void load()}>
              Reload
            </button>
          </div>
        </div>
      </form>

      <RecordingKnobs settings={settings} disabled={loading || saving} onChange={onKnob} />

      <section className="space-y-2" aria-labelledby="settings-host">
        <h2 id="settings-host" className="section-title">Host</h2>
        <dl className="surface px-4 py-2">
          <StatusRow
            label="Chrome"
            value={loading && !settings ? "…" : settings?.chrome_version || "unknown"}
            warn={!loading && !settings?.chrome_version}
          />
          <StatusRow
            label="Driver"
            value={
              loading && !settings
                ? "…"
                : [settings?.driver, settings?.driver_version].filter(Boolean).join(" ") || "unknown"
            }
            warn={!loading && !settings?.driver}
          />
        </dl>
      </section>
    </div>
  );
}
