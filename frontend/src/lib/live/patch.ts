import type { QueryClient, QueryKey } from "@tanstack/react-query";
import { keys } from "@/lib/keys";
import type { BotOut, ExportOut, JobOut, Listing, LiveEvent } from "@/lib/types";
import { ACTIVE_JOB_STATUSES } from "@/lib/types";

/** Fields that only list endpoints fill. A live event without them must not blank what is on screen. */
function mergeRow<T extends object>(old: T, next: T, keep: readonly (keyof T)[]): T {
  const merged = { ...old, ...next };
  for (const key of keep) if (next[key] == null) merged[key] = old[key];
  return merged;
}

export function patchList<T extends { id: string }>(list: readonly T[], next: T, keep: readonly (keyof T)[] = []): readonly T[] {
  const index = list.findIndex((item) => item.id === next.id);
  if (index === -1) return list;
  const copy = [...list];
  copy[index] = mergeRow(list[index] as T, next, keep);
  return copy;
}

interface Patched {
  found: boolean;
  statusChanged: boolean;
}

function patchListings<T extends { id: string; status: string }>(client: QueryClient, key: QueryKey, next: T, keep: readonly (keyof T)[]): Patched {
  const result: Patched = { found: false, statusChanged: false };
  client.setQueriesData<Listing<T>>({ queryKey: key }, (listing) => {
    if (!listing) return listing;
    const old = listing.items.find((item) => item.id === next.id);
    if (!old) return listing;
    result.found = true;
    result.statusChanged ||= old.status !== next.status;
    return { ...listing, items: patchList(listing.items, next, keep) as T[] };
  });
  return result;
}

/**
 * Writes one live event into the query cache.
 * Returns the keys that can no longer be trusted, for the caller to refetch (throttled: events arrive several times a second).
 */
export function applyEvent(client: QueryClient, event: LiveEvent): QueryKey[] {
  switch (event.type) {
    case "job.updated":
      return applyJob(client, event.data);
    case "bot.updated":
      return applyBot(client, event.data);
    case "export.updated":
      return applyExport(client, event.data);
    default:
      return []; // log lines and records go to whoever is listening
  }
}

function applyJob(client: QueryClient, job: JobOut): QueryKey[] {
  const known = client.getQueryData<JobOut>(keys.job(job.id));
  if (known && Date.parse(known.updated_at) > Date.parse(job.updated_at)) return []; // an older event overtaken by a refetch
  const statusChanged = known !== undefined && known.status !== job.status;
  client.setQueryData<JobOut>(keys.job(job.id), (old) => (old ? mergeRow(old, job, []) : old));
  const lists = patchListings<JobOut>(client, keys.jobLists, job, []);

  const stale: QueryKey[] = [];
  if (!lists.found || lists.statusChanged || statusChanged) stale.push(keys.jobLists, keys.overview());
  if (statusChanged || lists.statusChanged) {
    stale.push(keys.jobBots(job.id));
    if (!ACTIVE_JOB_STATUSES.includes(job.status)) stale.push(["job", job.id], keys.records(job.id), keys.facets(job.id), keys.exportLists, keys.projects);
    else if (job.status === "running") stale.push(keys.jobPart(job.id, "profile"));
  }
  return stale;
}

function applyBot(client: QueryClient, bot: BotOut): QueryKey[] {
  const keep = ["job_name"] as const;
  const stale: QueryKey[] = [];
  client.setQueryData<BotOut>(keys.bot(bot.id), (old) => (old ? mergeRow(old, bot, keep) : old));

  client.setQueryData<BotOut[]>(keys.jobBots(bot.job_id), (old) => {
    if (!old) return old;
    if (!old.some((item) => item.id === bot.id)) {
      stale.push(keys.jobBots(bot.job_id));
      return old;
    }
    return patchList(old, bot, keep) as BotOut[];
  });
  const lists = patchListings<BotOut>(client, keys.botLists, bot, keep);
  if (!lists.found || lists.statusChanged) stale.push(keys.botLists, keys.overview());
  return stale;
}

function applyExport(client: QueryClient, item: ExportOut): QueryKey[] {
  const lists = patchListings<ExportOut>(client, keys.exportLists, item, ["job_name"]);
  return lists.found ? [] : [keys.exportLists];
}

/** Collects stale keys and refetches each at most once per interval. */
export class Refetcher {
  private readonly waiting = new Map<string, QueryKey>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly client: Pick<QueryClient, "invalidateQueries">;
  private readonly interval: number;

  constructor(client: Pick<QueryClient, "invalidateQueries">, interval = 1500) {
    this.client = client;
    this.interval = interval;
  }

  add(stale: readonly QueryKey[]) {
    for (const key of stale) this.waiting.set(JSON.stringify(key), key);
    if (this.waiting.size && this.timer === undefined) this.timer = setTimeout(() => this.flush(), this.interval);
  }

  flush() {
    clearTimeout(this.timer);
    this.timer = undefined;
    for (const key of this.waiting.values()) void this.client.invalidateQueries({ queryKey: key });
    this.waiting.clear();
  }

  stop() {
    clearTimeout(this.timer);
    this.timer = undefined;
    this.waiting.clear();
  }
}
