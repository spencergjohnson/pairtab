import { useSyncExternalStore } from "react";
import { listBrowsers, subscribeEvents, type Browser, type PoolStats } from "./api";


export type Fleet = { browsers: Browser[]; pool: PoolStats | null; loaded: boolean; error: string | null };

let fleet: Fleet = { browsers: [], pool: null, loaded: false, error: null };
const listeners = new Set<() => void>();
let unsubscribe: (() => void) | null = null;

function update(patch: Partial<Fleet>) {
  fleet = { ...fleet, ...patch };
  for (const l of listeners) l();
}

export function refreshFleet(): Promise<void> {
  return listBrowsers().then(
    (d) => update({ browsers: d.browsers, pool: d.pool, loaded: true, error: null }),
    (e) => update({ error: String(e) }),
  );
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  if (!unsubscribe) {
    void refreshFleet();
    // Snapshot events carry the full list; anything else triggers a reload.
    unsubscribe = subscribeEvents((evt) =>
      Array.isArray(evt.browsers)
        ? update({ browsers: evt.browsers, loaded: true, ...(evt.pool ? { pool: evt.pool } : {}) })
        : void refreshFleet(),
    );
  }
  return () => {
    listeners.delete(listener);
    if (!listeners.size) {
      unsubscribe?.();
      unsubscribe = null;
    }
  };
}

export function useFleet(): Fleet {
  return useSyncExternalStore(subscribe, () => fleet);
}
