const XK_Return = 0xff0d;
const XK_Tab = 0xff09;
const XK_BackSpace = 0xff08;

export type VncKeyTarget = {
  viewOnly?: boolean;
  sendKey(keysym: number, code?: string, down?: boolean): void;
};


export function charToKeysym(ch: string): number {
  const cp = ch.codePointAt(0) ?? 0;
  if (cp <= 0xff) return cp;
  return 0x01000000 + cp;
}

// Do not call ungrab(); that removes key listeners.
export function releaseHeldKeys(rfb: object): void {
  (rfb as { _keyboard?: { _allKeysUp?: () => void } })._keyboard?._allKeysUp?.();
}

export function typeTextIntoVnc(rfb: VncKeyTarget, text: string): void {
  if (!text || rfb.viewOnly) return;
  releaseHeldKeys(rfb);
  for (const ch of text) {
    try {
      if (ch === "\r") continue;
      if (ch === "\n") rfb.sendKey(XK_Return, "Enter");
      else if (ch === "\t") rfb.sendKey(XK_Tab, "Tab");
      else if (ch === "\b") rfb.sendKey(XK_BackSpace, "Backspace");
      // Omit the HTML code so noVNC takes the plain keyEvent path (not QEMU scancode).
      else rfb.sendKey(charToKeysym(ch));
    } catch {
      return;
    }
  }
}
