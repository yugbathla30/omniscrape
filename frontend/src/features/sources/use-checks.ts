import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorText } from "@/lib/api";
import { savedIdentity } from "@/lib/identity";
import { keys } from "@/lib/keys";
import type { SourceCheck, SourceList } from "@/lib/types";

export type CheckState = { state: "waiting" } | { state: "checking" } | { state: "done"; check: SourceCheck } | { state: "error"; message: string };

const AT_ONCE = 4;

/** Checks addresses a few at a time and reports each one as it comes in. */
export function useChecks() {
  const client = useQueryClient();
  const [checks, setChecks] = useState<ReadonlyMap<string, CheckState>>(new Map());
  const [running, setRunning] = useState(false);
  const abort = useRef<AbortController | null>(null);
  useEffect(() => () => abort.current?.abort(), []);

  const note = useCallback((url: string, state: CheckState | null) => {
    setChecks((old) => {
      const next = new Map(old);
      if (state) next.set(url, state);
      else next.delete(url);
      return next;
    });
  }, []);

  const run = useCallback(
    async (urls: readonly string[]) => {
      abort.current?.abort();
      const controller = new AbortController();
      abort.current = controller;
      const queue = [...new Set(urls)];
      for (const url of queue) note(url, { state: "waiting" });
      setRunning(true);
      const worker = async () => {
        for (let url = queue.shift(); url !== undefined && !controller.signal.aborted; url = queue.shift()) {
          note(url, { state: "checking" });
          try {
            const check = await api.sources.check({ url, identity: savedIdentity() }, controller.signal);
            note(url, { state: "done", check });
            client.setQueryData<SourceList>(keys.sources, (old) => old && { ...old, items: old.items.map((item) => (item.id === check.source_id ? { ...item, last_check: check } : item)) });
          } catch (error) {
            if (!controller.signal.aborted) note(url, { state: "error", message: errorText(error) });
          }
        }
      };
      await Promise.all(Array.from({ length: AT_ONCE }, worker));
      if (abort.current === controller) setRunning(false);
    },
    [client, note],
  );

  const stop = useCallback(() => {
    abort.current?.abort();
    setRunning(false);
    setChecks((old) => new Map([...old].filter(([, item]) => item.state === "done" || item.state === "error")));
  }, []);

  return { checks, running, run, stop };
}
