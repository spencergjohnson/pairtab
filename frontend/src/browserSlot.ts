/** Pool slot ids start at 0. Do not treat 0 as “no browser”. */

export function validBrowserSlotId(id: unknown): id is number {
  return typeof id === "number" && Number.isFinite(id) && id >= 0;
}
