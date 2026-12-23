import { describe, expect, it } from "vitest";
import { emptyForm } from "@/lib/job-form";
import { openDataFor, withOpenData } from "@/lib/open-data";
import type { SourceOut } from "@/lib/types";

const source = (id: string, homepage: string, feeds: string[], needs: unknown[] = [], pages = 5) =>
  ({ id, name: id, homepage, domains: [], presets: feeds.length ? [{ id: "a", label: "A", description: "", needs, config: { start_urls: feeds, bot_types: ["api", "validation"], data_types: ["api"], max_pages: pages, crawl_delay_seconds: 1, max_concurrency: 1 } }] : [] }) as unknown as SourceOut;

const SOURCES = [
  source("wsj", "https://www.wsj.com/market-data", ["https://feeds.example/a", "https://feeds.example/b"]),
  source("coins", "https://coins.example/en", ["https://api.coins.example/v3"], [], 4),
  source("sec", "https://www.sec.gov/edgar", ["https://www.sec.gov/files/x.json"], [{ kind: "identity" }]),
  source("lse", "https://lse.example/", []),
];

describe("open data in place of pages", () => {
  it("knows front pages, and leaves pages further inside alone", () => {
    const found = openDataFor(["https://wsj.com", "https://www.wsj.com/market-data/", "https://www.wsj.com/market-data/bonds", "https://wsj.com/?q=1", "https://lse.example/", "https://other.example/"], SOURCES);
    expect(found.map((item) => item.url)).toEqual(["https://wsj.com", "https://www.wsj.com/market-data/"]);
  });

  it("swaps addresses and keeps the others", () => {
    const form = { ...emptyForm(), urls: "wsj.com\nhttps://other.example/\nhttps://www.sec.gov/edgar" };
    const next = withOpenData(form, openDataFor(["https://wsj.com", "https://other.example/", "https://www.sec.gov/edgar"], SOURCES));
    expect(next.urls.split("\n")).toEqual(["https://feeds.example/a", "https://feeds.example/b", "https://other.example/", "https://www.sec.gov/edgar"]);
    expect(next.maxDepth).toBe(form.maxDepth);
  });

  it("takes over the settings when only data is left", () => {
    const next = withOpenData({ ...emptyForm(), urls: "wsj.com coins.example" }, openDataFor(["https://wsj.com", "https://coins.example"], SOURCES));
    expect(next).toMatchObject({ maxDepth: "0", maxPages: "10", render: "never", useSitemap: false, botTypes: ["api", "validation"] });
  });
});
