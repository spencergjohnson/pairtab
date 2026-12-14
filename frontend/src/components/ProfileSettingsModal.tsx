import { useEffect, useState, type ReactNode } from "react";
import { patchProfile, type ProfileInfo } from "../api";
import { profileMeta, type LaunchOpts } from "../profileLaunch";
import Modal from "./Modal";
import ProxyEgressFields from "./ProxyEgressFields";

export type ProfileLabel = "human" | "agent";

export function profileLabelOf(p: ProfileInfo | null | undefined): ProfileLabel {
  return p?.label === "agent" ? "agent" : "human";
}

function Section({ title, loose, children }: { title: string; loose?: boolean; children: ReactNode }) {
  return (
    <div className={loose ? "space-y-1.5" : "space-y-1"}>
      <div className="text-xs text-slate-500">{title}</div>
      {children}
    </div>
  );
}

type Props = {
  profile: ProfileInfo;
  busy?: boolean;
  running?: boolean;
  onClose: () => void;
  onLabelChange: (name: string, label: ProfileLabel) => void;
  onLaunchWithProxy: (opts: LaunchOpts) => void;
  onDelete: () => void;
};

export default function ProfileSettingsModal({
  profile,
  busy,
  running,
  onClose,
  onLabelChange,
  onLaunchWithProxy,
  onDelete,
}: Props) {
  const [label, setLabel] = useState<ProfileLabel>(profileLabelOf(profile));
  const [patching, setPatching] = useState(false);
  const [labelError, setLabelError] = useState<string | null>(null);
  const [editProxy, setEditProxy] = useState(profile.proxy ?? "");
  const [editClearProxy, setEditClearProxy] = useState(false);

  useEffect(() => {
    setLabel(profileLabelOf(profile));
    setEditProxy(profile.proxy ?? "");
    setEditClearProxy(false);
    setLabelError(null);
  }, [profile]);

  async function setProfileLabel(next: ProfileLabel) {
    if (patching || next === label) return;
    setPatching(true);
    setLabelError(null);
    try {
      const res = await patchProfile(profile.name, { label: next });
      setLabel(res.label);
      onLabelChange(profile.name, res.label);
    } catch (err) {
      setLabelError(String(err));
    } finally {
      setPatching(false);
    }
  }

  const geoLine = [profile.geo?.city, profile.geo?.timezone, profile.geo?.country_code].filter(Boolean).join(" · ");

  return (
    <Modal
      label={`settings · ${profile.name}`}
      onClose={onClose}
      className="flex flex-col w-[min(96vw,420px)] max-h-[min(92vh,640px)]"
    >
      <div className="shrink-0 border-b border-border px-3 py-2.5 flex items-center justify-between gap-2">
        <h2 className="text-sm text-slate-100 truncate">{profile.name}</h2>
        <button type="button" className="btn-ghost btn-sm shrink-0" onClick={onClose}>
          Close
        </button>
      </div>

      <div className="flex-1 min-h-0 overflow-auto p-3 space-y-4">
        <Section title="tab" loose>
          <div className="flex gap-1.5">
            {(["human", "agent"] as const).map((opt) => (
              <button
                key={opt}
                type="button"
                disabled={patching || busy}
                onClick={() => void setProfileLabel(opt)}
                className={label === opt ? "chip chip-on" : "chip"}
              >
                {opt}
              </button>
            ))}
          </div>
          <p className="text-[11px] text-slate-500">display only — which tab this icon sits on</p>
          {labelError && <p className="text-xs text-red-300">{labelError}</p>}
        </Section>

        <Section title="status">
          <div className="text-sm text-slate-300">{running ? "running" : "idle"}</div>
        </Section>

        <Section title="geo">
          <div className="text-sm text-slate-300 break-words">{geoLine || "—"}</div>
        </Section>

        <Section title="proxy" loose>
          <div className="text-[11px] text-slate-500 mb-1">current: {profileMeta(profile)}</div>
          <ProxyEgressFields
            compact
            proxy={editProxy}
            onProxyChange={setEditProxy}
            clearProxy={editClearProxy}
            onClearProxyChange={setEditClearProxy}
          />
          <button
            type="button"
            className="btn-ok text-xs w-full mt-1"
            disabled={busy}
            onClick={() =>
              onLaunchWithProxy({
                proxy: editClearProxy ? undefined : editProxy.trim() || undefined,
                clearProxy: editClearProxy,
              })
            }
          >
            {busy ? "…" : "launch with proxy"}
          </button>
        </Section>

        <div className="pt-2 border-t border-border">
          <button
            type="button"
            className="btn-ghost text-xs text-red-300/90 w-full !justify-center"
            disabled={busy}
            onClick={onDelete}
          >
            delete profile
          </button>
        </div>
      </div>
    </Modal>
  );
}
