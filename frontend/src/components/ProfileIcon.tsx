import type { ProfileInfo } from "../api";
import { profileInitials, profileIconPalette, profileMeta } from "../profileLaunch";
import { useTheme } from "../useTheme";

type Props = {
  profile: ProfileInfo;
  running?: boolean;
  busy?: boolean;
  onLaunch: () => void;
  onOpenSettings: () => void;
};

export default function ProfileIcon({ profile, running, busy, onLaunch, onOpenSettings }: Props) {
  const { theme } = useTheme();
  const palette = profileIconPalette(profile.name, theme);
  const meta = profileMeta(profile);

  return (
    <div className={`profile-icon ${running ? "profile-icon-live" : ""}`}>
      <button
        type="button"
        className="profile-icon-face"
        style={{ backgroundImage: `linear-gradient(145deg, ${palette.from} 0%, ${palette.to} 100%)`, color: palette.ink }}
        disabled={busy}
        onClick={onLaunch}
        title={`${running ? "open" : "launch"} ${profile.name} · ${meta}`}
      >
        <span className="profile-icon-glyph">{profileInitials(profile.name)}</span>
        {running && <span className="profile-icon-dot" aria-label="running" />}
        {busy && <span className="profile-icon-busy">…</span>}
      </button>

      <div className="profile-icon-label">
        <button type="button" className="profile-icon-name" disabled={busy} onClick={onLaunch} title={meta}>
          {profile.name}
        </button>
        <div className="profile-icon-meta" title={meta}>
          {running ? "running" : meta}
        </div>
      </div>

      <div className="profile-icon-actions profile-icon-actions-visible">
        <button type="button" className="btn-ghost text-xs !py-0.5 !px-2" disabled={busy} onClick={onOpenSettings}>
          settings
        </button>
      </div>
    </div>
  );
}
