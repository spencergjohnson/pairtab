import { isAssistAttention, isGoogleCaptcha, releaseBrowser, type Browser } from "./api";


export function browserStatus(b: Browser, weHoldLease = false): [string, string] {
  if (isAssistAttention(b.attention)) {
    return [
      "status-attention animate-pulse motion-reduce:animate-none",
      isGoogleCaptcha(b.attention) ? "GOOGLE CAPTCHA" : "CAPTCHA",
    ];
  }
  if (b.state === "failed") return ["status-attention", "failed"];
  if (b.state === "pending") return ["bg-panel text-slate-200 border border-border", "spawning…"];
  if (b.state === "terminating") return ["bg-panel text-slate-400 border border-border", "terminating…"];
  if (b.leased) {
    return ["status-busy", weHoldLease ? "leased · you" : `leased${b.leased_by ? ` · ${b.leased_by}` : ""}`];
  }
  return ["status-free", "idle"];
}


export async function terminateBrowser(b: Browser): Promise<boolean> {
  const label = b.profile ? `@${b.profile} (#${b.id})` : `#${b.id}`;
  if (!window.confirm(`Terminate browser ${label}?\n\nThis stops and removes the container.`)) return false;
  await releaseBrowser({ browser_id: b.id, force: true, terminate: true });
  return true;
}
