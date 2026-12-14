import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { listProfiles, deleteProfile, patchProfile, GEO_CHECK_URL, type ProfileInfo } from "../api";
import { takeLaunchProfile, launchProfile, type LaunchOpts } from "../profileLaunch";
import { refreshFleet, useFleet } from "../useFleet";
import ProfileIcon from "./ProfileIcon";
import ProfileSettingsModal, { profileLabelOf, type ProfileLabel } from "./ProfileSettingsModal";
import ProxyEgressFields from "./ProxyEgressFields";

function profileMatchesQuery(p: ProfileInfo, q: string): boolean {
  const hay = [p.name, p.proxy, p.geo?.city, p.geo?.timezone, p.geo?.country_code].join(" ");
  return hay.toLowerCase().includes(q);
}

export default function ProfilesPage() {
  const { browsers, error: fleetError } = useFleet();
  const [profiles, setProfiles] = useState<ProfileInfo[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [newProfile, setNewProfile] = useState("");
  const [newProxy, setNewProxy] = useState("");
  const [newLabel, setNewLabel] = useState<ProfileLabel>("human");
  const [settingsName, setSettingsName] = useState<string | null>(null);
  const [busyName, setBusyName] = useState<string | null>(null);
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const launchStarted = useRef(false);

  const tab: ProfileLabel = searchParams.get("tab") === "agent" ? "agent" : "human";
  const query = (searchParams.get("q") || "").trim().toLowerCase();
  const wantNew = searchParams.get("new") === "1";

  const setParam = useCallback(
    (key: string, value: string | null) => {
      const params = new URLSearchParams(searchParams);
      if (value) params.set(key, value);
      else params.delete(key);
      setSearchParams(params, { replace: true });
    },
    [searchParams, setSearchParams],
  );
  const setTab = (next: ProfileLabel) => setParam("tab", next === "human" ? null : next);

  const refreshProfiles = useCallback(() => {
    listProfiles().then(setProfiles).catch(() => {});
  }, []);

  // Profiles change as browsers come and go (geo, proxy).
  useEffect(() => refreshProfiles(), [browsers, refreshProfiles]);

  const doLaunch = useCallback(
    async (profile: string, opts?: LaunchOpts): Promise<boolean> => {
      const name = profile.trim();
      if (!name) return false;
      setBusyName(name);
      setLaunching(true);
      setError(null);
      const result = await launchProfile(name, browsers, navigate, opts);
      if (!result.ok) setError(result.error ?? "launch failed");
      else refreshProfiles();
      setLaunching(false);
      setBusyName(null);
      return result.ok;
    },
    [browsers, navigate, refreshProfiles],
  );

  useEffect(() => {
    if (launchStarted.current) return;
    const profile = takeLaunchProfile();
    if (!profile) return;
    launchStarted.current = true;
    void doLaunch(profile);
  }, [doLaunch]);

  useEffect(() => {
    if (!wantNew) return;
    setShowCreate(true);
    setParam("new", null);
  }, [wantNew, setParam]);

  function resetCreate() {
    setNewProfile("");
    setNewProxy("");
    setNewLabel("human");
  }

  async function createProfile(e: React.FormEvent) {
    e.preventDefault();
    const name = newProfile.trim();
    if (!name) return;
    setBusyName(name);
    setLaunching(true);
    setError(null);
    try {
      await patchProfile(name, { label: newLabel });
      const proxy = newProxy.trim();
      const ok = await doLaunch(name, proxy ? { proxy } : {});
      if (ok) {
        setShowCreate(false);
        resetCreate();
        setTab(newLabel);
      } else {
        refreshProfiles();
      }
    } catch (err) {
      setError(String(err));
      setLaunching(false);
      setBusyName(null);
    }
  }

  async function onDelete(name: string) {
    if (!window.confirm(`delete profile "${name}"?`)) return;
    setBusyName(name);
    setError(null);
    try {
      await deleteProfile(name);
      if (settingsName === name) setSettingsName(null);
      refreshProfiles();
      void refreshFleet();
    } catch (err) {
      setError(String(err));
    } finally {
      setBusyName(null);
    }
  }

  const browserOf = (name: string) => browsers.find((b) => b.profile === name);

  const groups = useMemo(() => {
    const group = (label: ProfileLabel) => {
      const all = profiles.filter((p) => profileLabelOf(p) === label);
      return { all, matches: all.filter((p) => profileMatchesQuery(p, query)) };
    };
    return { human: group("human"), agent: group("agent") };
  }, [profiles, query]);

  const otherTab: ProfileLabel = tab === "agent" ? "human" : "agent";
  const visible = groups[tab === "agent" ? "agent" : "human"].matches;
  const otherMatchCount = groups[otherTab].matches.length;
  const anyRunning = (label: ProfileLabel) => groups[label].all.some((p) => browserOf(p.name));

  const settingsProfile = profiles.find((p) => p.name === settingsName) ?? null;
  const patchLocal = (name: string, patch: Partial<ProfileInfo>) =>
    setProfiles((prev) => prev.map((p) => (p.name === name ? { ...p, ...patch } : p)));

  return (
    <div className="px-6 py-5">
      <div className="flex flex-wrap items-start justify-between gap-3 mb-5">
        <div>
          <h1 className="page-title">Profiles</h1>
          <p className="text-sm text-slate-400 mt-0.5">
            Saved browser identities — click one to launch it and open the live view.
          </p>
        </div>
        <button
          type="button"
          className="btn-chrome"
          onClick={() => {
            setShowCreate(!showCreate);
            if (showCreate) resetCreate();
          }}
        >
          {showCreate ? "Cancel" : "New profile"}
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-3 mb-4">
        <div className="flex gap-1 p-0.5 rounded border border-border bg-panel/40">
          {(["human", "agent"] as const).map((id) => {
            const count = groups[id].all.length;
            const matchCount = groups[id].matches.length;
            const running = anyRunning(id);
            const active = tab === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => setTab(id)}
                className={`text-xs px-3 py-1.5 rounded transition-colors inline-flex items-center gap-1.5 ${
                  active
                    ? "bg-panel-2 text-slate-100 border border-border font-semibold"
                    : "text-slate-400 hover:text-slate-200 border border-transparent"
                }`}
              >
                <span className="capitalize">{id}</span>
                <span className={active ? "text-slate-400" : "text-slate-600"}>
                  {query && active ? matchCount : count}
                </span>
                {running && (
                  <span className="inline-block w-1.5 h-1.5 rounded-full live-dot" title="has running profile" />
                )}
                {query && !active && matchCount > 0 && <span className="text-accent/80">{matchCount}</span>}
              </button>
            );
          })}
        </div>
        <input
          value={searchParams.get("q") || ""}
          onChange={(e) => setParam("q", e.target.value.trim() || null)}
          placeholder="filter profiles"
          className="input-chrome px-2 py-1 text-xs text-slate-200 w-44"
        />
      </div>

      {showCreate && (
        <form onSubmit={createProfile} className="surface p-4 mb-5 flex flex-wrap gap-2 items-center">
          <span className="text-sm text-slate-400">name:</span>
          <input
            value={newProfile}
            onChange={(e) => setNewProfile(e.target.value)}
            placeholder="my-profile"
            className="input-chrome px-2 py-1 font-mono text-sm flex-1 max-w-sm"
            autoFocus
            required
          />
          <div className="flex gap-1">
            {(["human", "agent"] as const).map((opt) => (
              <button
                key={opt}
                type="button"
                onClick={() => setNewLabel(opt)}
                className={`text-xs px-2.5 py-1 rounded border ${
                  newLabel === opt
                    ? "border-accent/60 bg-accent/15 text-accent"
                    : "border-border text-slate-400 hover:text-slate-200"
                }`}
              >
                {opt}
              </button>
            ))}
          </div>
          <ProxyEgressFields proxy={newProxy} onProxyChange={setNewProxy} />
          <button type="submit" disabled={!!busyName} className="btn-ok">
            {busyName ? "Creating…" : "Create & launch"}
          </button>
          <span className="text-xs text-slate-500 w-full">
            spawns a browser and opens {GEO_CHECK_URL}. on the browser page:
            take over → set geo → auto-fill, then save & apply. tab label is
            display-only.
          </span>
        </form>
      )}

      {launching && !error && (
        <div className="surface text-slate-300 px-3 py-2 mb-4 text-sm">
          launching profile…
        </div>
      )}
      {(error || fleetError) && <div className="banner-bad mb-4">{error || fleetError}</div>}

      {profiles.length === 0 && !showCreate ? (
        <div className="text-slate-500 py-16 text-sm text-center">
          no saved profiles —{" "}
          <button type="button" className="text-accent hover:underline" onClick={() => setShowCreate(true)}>
            Create a profile
          </button>
        </div>
      ) : visible.length === 0 ? (
        <div className="text-slate-500 py-12 text-sm text-center space-y-2">
          <div>
            {query
              ? `no ${tab} profiles match “${searchParams.get("q")}”`
              : `no ${tab} profiles yet`}
          </div>
          {query && otherMatchCount > 0 && (
            <button type="button" className="text-accent hover:underline" onClick={() => setTab(otherTab)}>
              {otherMatchCount} on {otherTab}
            </button>
          )}
          {!query && tab === "agent" && (
            <div className="text-xs text-slate-600">
              move a profile here from settings → agent
            </div>
          )}
        </div>
      ) : (
        <div className="profile-icon-grid">
          {visible.map((p) => (
            <ProfileIcon
              key={p.name}
              profile={p}
              running={!!browserOf(p.name)}
              busy={busyName === p.name}
              onLaunch={() => void doLaunch(p.name)}
              onOpenSettings={() => setSettingsName(p.name)}
            />
          ))}

          {!showCreate && tab === "human" && (
            <button type="button" className="profile-icon-new" onClick={() => setShowCreate(true)}>
              <span className="profile-icon-new-face">+</span>
              <span className="profile-icon-new-label">new</span>
            </button>
          )}
        </div>
      )}

      {settingsProfile && (
        <ProfileSettingsModal
          profile={settingsProfile}
          busy={busyName === settingsProfile.name}
          running={!!browserOf(settingsProfile.name)}
          onClose={() => setSettingsName(null)}
          onLabelChange={(name, label) => patchLocal(name, { label })}
          onLaunchWithProxy={(opts) => void doLaunch(settingsProfile.name, opts)}
          onDelete={() => void onDelete(settingsProfile.name)}
        />
      )}
    </div>
  );
}
