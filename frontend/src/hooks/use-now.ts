import { useSyncExternalStore } from "react";

/** One timer for everything on screen that moves with the clock. */
let now = Date.now();
let timer: ReturnType<typeof setInterval> | undefined;
const watchers = new Set<() => void>();

function watch(callback: () => void) {
  watchers.add(callback);
  timer ??= setInterval(() => {
    now = Date.now();
    for (const watcher of watchers) watcher();
  }, 1000);
  return () => {
    watchers.delete(callback);
    if (!watchers.size) {
      clearInterval(timer);
      timer = undefined;
    }
  };
}

/** The current time, refreshed every second. */
export function useNow(): number {
  return useSyncExternalStore(watch, () => now);
}
