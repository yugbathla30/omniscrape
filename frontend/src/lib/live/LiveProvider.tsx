import { useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { keys } from "@/lib/keys";
import { applyEvent, Refetcher } from "@/lib/live/patch";
import { LiveSocket, liveUrl, type LiveState } from "@/lib/live/socket";
import { tapes } from "@/lib/live/tape";
import type { LiveEvent } from "@/lib/types";

type Listener = (event: LiveEvent) => void;

interface Live {
  state: LiveState;
  /** Counts up each time the connection returns after a gap. */
  recoveries: number;
  listen: (listener: Listener) => () => void;
  subscribe: (jobId: string | null) => () => void;
  reconnect: () => void;
}

const LiveContext = createContext<Live | null>(null);

export function LiveProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const [state, setState] = useState<LiveState>("connecting");
  const [recoveries, setRecoveries] = useState(0);
  const [hub] = useState(() => new Hub());

  useEffect(() => {
    const refetcher = new Refetcher(client);
    const socket = new LiveSocket({
      url: liveUrl(),
      onState: setState,
      onEvent: (event) => {
        if (event.type === "bot.updated") tapes.observe(event.data);
        refetcher.add(applyEvent(client, event));
        hub.emit(event);
      },
      onRecovered: () => {
        setRecoveries((count) => count + 1);
        void client.invalidateQueries({ predicate: (query) => query.queryKey[0] !== keys.auth[0] });
      },
      onTrouble: () => void client.invalidateQueries({ queryKey: keys.auth }),
    });
    hub.attach(socket);
    socket.start();
    return () => {
      hub.attach(null);
      socket.stop();
      refetcher.stop();
      tapes.clear();
    };
  }, [client, hub]);

  const value = useMemo<Live>(
    () => ({ state, recoveries, listen: hub.listen, subscribe: hub.subscribe, reconnect: hub.reconnect }),
    [state, recoveries, hub],
  );
  return <LiveContext value={value}>{children}</LiveContext>;
}

/** Connects mounted components to the one socket. The most recently mounted subscriber decides which job's log lines are sent. */
class Hub {
  private readonly listeners = new Set<Listener>();
  private topics: { jobId: string | null }[] = [];
  private socket: LiveSocket | null = null;

  attach(socket: LiveSocket | null) {
    this.socket = socket;
    const current = this.topics.at(-1);
    if (current) socket?.subscribe(current.jobId);
  }

  emit(event: LiveEvent) {
    for (const listener of this.listeners) listener(event);
  }

  listen = (listener: Listener) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  subscribe = (jobId: string | null) => {
    const topic = { jobId };
    this.topics.push(topic);
    this.socket?.subscribe(jobId);
    return () => {
      this.topics = this.topics.filter((item) => item !== topic);
      const current = this.topics.at(-1);
      if (current) this.socket?.subscribe(current.jobId);
    };
  };

  reconnect = () => this.socket?.reconnectNow();
}

// eslint-disable-next-line react-refresh/only-export-components
export function useLive(): Live {
  const live = useContext(LiveContext);
  if (!live) throw new Error("useLive needs a LiveProvider");
  return live;
}

/** Runs the callback for every live event while mounted. */
// eslint-disable-next-line react-refresh/only-export-components
export function useLiveEvents(listener: Listener) {
  const { listen } = useLive();
  const latest = useRef(listener);
  useEffect(() => {
    latest.current = listener;
  });
  useEffect(() => listen((event) => latest.current(event)), [listen]);
}
