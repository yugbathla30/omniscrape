import type { LiveEvent, ServerMessage } from "@/lib/types";

/** connecting: first attempt. open: receiving events. waiting: lost, will retry. closed: stopped on purpose. */
export type LiveState = "connecting" | "open" | "waiting" | "closed";

interface Options {
  url: string;
  onEvent: (event: LiveEvent) => void;
  onState: (state: LiveState) => void;
  /** The connection is back after a gap. Events in between are lost, so refetch. */
  onRecovered: () => void;
  /** Called after repeated failures. The session may have ended. */
  onTrouble: () => void;
  create?: (url: string) => WebSocket;
}

const SILENCE_LIMIT_MS = 50_000; // the server pings every 20 s
const MAX_WAIT_MS = 20_000;
const SESSION_ENDED = 1008; // policy violation: the server wants a sign-in
const EVENT_TYPES = new Set(["job.updated", "bot.updated", "log", "record.created", "export.updated"]);

function isLiveEvent(message: ServerMessage): message is LiveEvent {
  return EVENT_TYPES.has(message.type) && "data" in message;
}

export function backoff(attempt: number, random = Math.random()): number {
  const ceiling = Math.min(MAX_WAIT_MS, 1000 * 2 ** Math.min(attempt, 10));
  return Math.round(ceiling / 2 + (ceiling / 2) * random);
}

export class LiveSocket {
  private socket: WebSocket | null = null;
  private retry: ReturnType<typeof setTimeout> | undefined;
  private watchdog: ReturnType<typeof setTimeout> | undefined;
  private attempts = 0;
  private wasOpen = false;
  private running = false;
  private topic: string | null | undefined; // undefined: job and bot updates only

  private readonly options: Options;

  constructor(options: Options) {
    this.options = options;
  }

  start() {
    if (this.running) return;
    this.running = true;
    window.addEventListener("online", this.reconnectNow);
    this.connect();
  }

  stop() {
    this.running = false;
    window.removeEventListener("online", this.reconnectNow);
    clearTimeout(this.retry);
    clearTimeout(this.watchdog);
    this.drop();
    this.options.onState("closed");
  }

  /** Ask for one job's log lines and records, or everyone's with null. */
  subscribe(jobId: string | null) {
    if (this.topic === jobId) return;
    this.topic = jobId;
    if (this.wasOpen) this.sendTopic();
  }

  readonly reconnectNow = () => {
    if (!this.running || this.socket?.readyState === WebSocket.OPEN) return;
    clearTimeout(this.retry);
    this.drop();
    this.connect();
  };

  private sendTopic() {
    if (this.topic !== undefined && this.socket?.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ type: "subscribe", job_id: this.topic }));
    }
  }

  private connect() {
    this.options.onState(this.wasOpen || this.attempts ? "waiting" : "connecting");
    const socket = (this.options.create ?? ((url) => new WebSocket(url)))(this.options.url);
    this.socket = socket;
    this.watch();
    socket.onmessage = (message) => {
      if (this.socket !== socket) return;
      this.watch();
      let parsed: ServerMessage;
      try {
        parsed = JSON.parse(String(message.data)) as ServerMessage;
      } catch {
        return;
      }
      if (parsed.type === "ready") {
        const recovered = this.wasOpen;
        this.attempts = 0;
        this.wasOpen = true;
        this.sendTopic();
        this.options.onState("open");
        if (recovered) this.options.onRecovered();
      } else if (isLiveEvent(parsed)) {
        this.options.onEvent(parsed);
      }
    };
    socket.onclose = (event) => {
      if (this.socket !== socket) return;
      if (event.code === SESSION_ENDED) this.options.onTrouble();
      this.lost();
    };
  }

  private watch() {
    clearTimeout(this.watchdog);
    this.watchdog = setTimeout(() => {
      this.drop();
      this.lost();
    }, SILENCE_LIMIT_MS);
  }

  private lost() {
    if (!this.running) return;
    clearTimeout(this.watchdog);
    this.socket = null;
    this.options.onState("waiting");
    const wait = backoff(this.attempts);
    this.attempts += 1;
    if (this.attempts % 3 === 0) this.options.onTrouble();
    clearTimeout(this.retry);
    this.retry = setTimeout(() => this.connect(), wait);
  }

  private drop() {
    const socket = this.socket;
    this.socket = null;
    if (!socket) return;
    socket.onclose = null;
    socket.onmessage = null;
    socket.close();
  }
}

export function liveUrl(location: Pick<Location, "protocol" | "host"> = window.location): string {
  return `${location.protocol === "https:" ? "wss:" : "ws:"}//${location.host}/api/v1/ws`;
}
