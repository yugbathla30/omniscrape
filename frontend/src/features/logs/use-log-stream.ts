import { useCallback, useEffect, useReducer, useRef } from "react";
import { api, errorText } from "@/lib/api";
import { useLive, useLiveEvents } from "@/lib/live/LiveProvider";
import { matchesLog, mergeLogs, type LogFilter } from "@/lib/logs";
import type { LogOut } from "@/lib/types";

const PAGE = 200;
const GAP_PAGE = 500;
const CAP_FOLLOWING = 1500;
const CAP_READING = 6000; // while someone reads back, nothing they can see is thrown away early

interface State {
  status: "loading" | "ready" | "error";
  lines: LogOut[];
  hasOlder: boolean;
  loadingOlder: boolean;
  error: string | null;
}

type Action =
  | { type: "reset"; live: boolean }
  | { type: "loaded"; lines: LogOut[]; full: boolean }
  | { type: "failed"; error: string }
  | { type: "live"; lines: LogOut[]; cap: number }
  | { type: "older-start" }
  | { type: "older"; lines: LogOut[] }
  | { type: "older-failed"; error: string }
  | { type: "trim"; cap: number };

const initial: State = { status: "loading", lines: [], hasOlder: false, loadingOlder: false, error: null };

function reduce(state: State, action: Action): State {
  switch (action.type) {
    case "reset":
      return { ...initial, status: action.live ? "ready" : "loading" };
    case "loaded":
      return { ...state, status: "ready", error: null, lines: mergeLogs(action.lines, state.lines, CAP_READING), hasOlder: action.full };
    case "failed":
      return { ...state, status: state.lines.length ? "ready" : "error", error: action.error };
    case "live": {
      const lines = mergeLogs(state.lines, action.lines, action.cap);
      return { ...state, lines, hasOlder: state.hasOlder || (lines[0]?.seq ?? 0) > (state.lines[0]?.seq ?? Infinity) };
    }
    case "older-start":
      return { ...state, loadingOlder: true, error: null };
    case "older":
      return { ...state, loadingOlder: false, lines: mergeLogs(state.lines, action.lines, CAP_READING, "oldest"), hasOlder: action.lines.length === PAGE };
    case "older-failed":
      return { ...state, loadingOlder: false, error: action.error };
    case "trim":
      return state.lines.length > action.cap ? { ...state, lines: state.lines.slice(-action.cap), hasOlder: true } : state;
  }
}

const query = (filter: LogFilter) => ({ level: filter.levels, bot_id: filter.botId, search: filter.search.trim() });

/**
 * One job's log: the latest lines, then live ones as they happen, and older ones on request.
 * With `jobId` null it follows every job, from now on only, because the API keeps history per job.
 */
export function useLogStream(jobId: string | null, filter: LogFilter, following: boolean) {
  const { subscribe, recoveries } = useLive();
  const [state, dispatch] = useReducer(reduce, initial);
  const buffer = useRef<LogOut[]>([]);
  const lines = useRef<LogOut[]>([]);
  const cap = following ? CAP_FOLLOWING : CAP_READING;

  useEffect(() => {
    lines.current = state.lines;
  }, [state.lines]);

  useEffect(() => subscribe(jobId), [subscribe, jobId]);

  const load = useCallback(
    async (signal?: AbortSignal) => {
      if (jobId === null) return;
      try {
        const page = await api.jobs.logs(jobId, { ...query(filter), limit: PAGE }, signal);
        dispatch({ type: "loaded", lines: page, full: page.length === PAGE });
      } catch (error) {
        if (!signal?.aborted) dispatch({ type: "failed", error: errorText(error) });
      }
    },
    [jobId, filter],
  );

  useEffect(() => {
    const controller = new AbortController();
    buffer.current = [];
    dispatch({ type: "reset", live: jobId === null });
    void load(controller.signal);
    return () => controller.abort();
  }, [load, jobId]);

  // Lines can arrive by the hundred. They are added to the screen a few times a second.
  useLiveEvents((event) => {
    if (event.type !== "log" || (jobId !== null && event.job_id !== jobId)) return;
    if (matchesLog(event.data, filter)) buffer.current.push(event.data);
  });
  useEffect(() => {
    const timer = setInterval(() => {
      if (!buffer.current.length) return;
      dispatch({ type: "live", lines: buffer.current, cap });
      buffer.current = [];
    }, 200);
    return () => clearInterval(timer);
  }, [cap]);

  // After a dropped connection, fetch what was missed.
  const seen = useRef(recoveries);
  useEffect(() => {
    if (seen.current === recoveries) return;
    seen.current = recoveries;
    const last = lines.current.at(-1);
    if (jobId === null) return;
    if (!last) return void load();
    void api.jobs
      .logs(jobId, { ...query(filter), after_seq: last.seq, limit: GAP_PAGE })
      .then((missed) => {
        if (missed.length < GAP_PAGE) return dispatch({ type: "live", lines: missed, cap: CAP_READING });
        dispatch({ type: "reset", live: false }); // too much to catch up on: start again from the latest lines
        return load();
      })
      .catch((error: unknown) => dispatch({ type: "failed", error: errorText(error) }));
  }, [recoveries, jobId, filter, load]);

  const loadOlder = useCallback(async () => {
    const first = lines.current[0];
    if (jobId === null || !first) return;
    dispatch({ type: "older-start" });
    try {
      dispatch({ type: "older", lines: await api.jobs.logs(jobId, { ...query(filter), before_seq: first.seq, limit: PAGE }) });
    } catch (error) {
      dispatch({ type: "older-failed", error: errorText(error) });
    }
  }, [jobId, filter]);

  const trim = useCallback(() => dispatch({ type: "trim", cap: CAP_FOLLOWING }), []);
  return { ...state, loadOlder, reload: load, trim };
}
