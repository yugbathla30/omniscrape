import { QueryClient } from "@tanstack/react-query";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { keys } from "@/lib/keys";
import { applyEvent, Refetcher } from "@/lib/live/patch";
import type { BotOut, JobOut, LiveEvent } from "@/lib/types";

const job = (patch: Partial<JobOut> = {}) => ({ id: "j1", status: "running", updated_at: "2026-12-23T10:00:00Z", pages_crawled: 1, ...patch }) as JobOut;
const bot = (patch: Partial<BotOut> = {}) => ({ id: "b1", job_id: "j1", status: "running", job_name: null, pages_processed: 1, ...patch }) as BotOut;
const event = (type: string, data: unknown) => ({ type, job_id: "j1", data }) as LiveEvent;

let client: QueryClient;
beforeEach(() => {
  client = new QueryClient();
});

describe("applyEvent", () => {
  it("updates a job on every screen that shows it", () => {
    client.setQueryData(keys.job("j1"), job());
    client.setQueryData(keys.jobList({}), { items: [job(), job({ id: "j2" })], total: 2 });
    const stale = applyEvent(client, event("job.updated", job({ pages_crawled: 9, updated_at: "2026-12-23T10:00:01Z" })));
    expect(client.getQueryData<JobOut>(keys.job("j1"))?.pages_crawled).toBe(9);
    expect(client.getQueryData<{ items: JobOut[] }>(keys.jobList({}))?.items.map((item) => item.pages_crawled)).toEqual([9, 1]);
    expect(stale).toEqual([]);
  });

  it("ignores an event that is older than what is shown", () => {
    client.setQueryData(keys.job("j1"), job({ status: "completed" }));
    applyEvent(client, event("job.updated", job({ updated_at: "2026-12-23T09:59:00Z" })));
    expect(client.getQueryData<JobOut>(keys.job("j1"))?.status).toBe("completed");
  });

  it("refetches lists and results when a job ends", () => {
    client.setQueryData(keys.job("j1"), job());
    const stale = applyEvent(client, event("job.updated", job({ status: "completed", updated_at: "2026-12-23T10:01:00Z" })));
    expect(stale).toEqual(expect.arrayContaining([keys.jobLists, keys.records("j1"), keys.exportLists]));
  });

  it("keeps the job name that live events leave out", () => {
    client.setQueryData(keys.botList({}), { items: [bot({ job_name: "Openings" })], total: 1 });
    applyEvent(client, event("bot.updated", bot({ pages_processed: 5 })));
    expect(client.getQueryData<{ items: BotOut[] }>(keys.botList({}))?.items[0]).toMatchObject({ job_name: "Openings", pages_processed: 5 });
  });

  it("asks for the list when an unknown bot appears", () => {
    client.setQueryData(keys.jobBots("j1"), []);
    expect(applyEvent(client, event("bot.updated", bot()))).toContainEqual(keys.jobBots("j1"));
  });
});

describe("Refetcher", () => {
  it("refetches each key once per interval", () => {
    vi.useFakeTimers();
    const invalidateQueries = vi.fn().mockResolvedValue(undefined);
    const refetcher = new Refetcher({ invalidateQueries }, 1000);
    refetcher.add([keys.jobLists]);
    refetcher.add([keys.jobLists, keys.projects]);
    vi.advanceTimersByTime(1000);
    expect(invalidateQueries).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
