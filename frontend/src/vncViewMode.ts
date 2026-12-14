export type VncViewMode = "fit" | "pan";

export type RfbViewTarget = {
  scaleViewport: boolean;
  clipViewport: boolean;
  dragViewport: boolean;
};


export function applyRfbViewMode(rfb: RfbViewTarget, mode: VncViewMode): void {
  const fit = mode === "fit";
  // Order matters: noVNC lets scaleViewport trump clipViewport.
  rfb.scaleViewport = fit;
  rfb.clipViewport = !fit;
  rfb.dragViewport = !fit;
}
