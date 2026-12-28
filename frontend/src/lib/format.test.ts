import { describe, expect, it } from "vitest";
import { formatBytes, formatDuration, formatNumber, formatPercent, formatValue, jobName, secondsBetween } from "@/lib/format";
import { readFilters } from "@/lib/filters";

describe("formatters", () => {
  it("never rounds an imperfect share up to perfect", () => {
    expect(formatPercent(0.9999)).not.toBe("100%");
    expect(formatPercent(1)).toBe("100%");
    expect(formatPercent(null)).toBe("–");
  });
  it("shows small, long and large numbers as numbers", () => {
    expect([0.00000842, 1e-7, 189.3000030517578, -0.35, 1200000000000, 4.2069e23, 0].map(formatValue)).toEqual(["0.00000842", "0.0000001", "189.300003", "-0.35", "1200000000000", "420690000000000000000000", "0"]);
    expect([189.3000030517578, 0.000008421234567].map(formatNumber)).toEqual(["189.3000030517578", "0.000008421234567"]);
  });
  it("names a crawl after the site and the clock on the wall", () => {
    expect(jobName("https://www.example.com/jobs", new Date(2026, 11, 28, 16, 33))).toMatch(/^example\.com, \S+ \S+ 16:33$/);
  });
  it("writes sizes and durations briefly", () => {
    expect([formatBytes(0), formatBytes(1500), formatBytes(124_000_000)]).toEqual(["0 B", "1.5 KB", "124 MB"]);
    expect([formatDuration(5), formatDuration(240), formatDuration(3720), formatDuration(-1)]).toEqual(["5s", "4m 0s", "1h 2m", "–"]);
  });
  it("counts to now while something still runs", () => {
    expect(secondsBetween("2026-12-23T10:00:00Z", null, Date.parse("2026-12-23T10:00:30Z"))).toBe(30);
    expect(secondsBetween(null, null)).toBeNull();
  });
});

describe("readFilters", () => {
  it("survives whatever is in the address bar", () => {
    for (const text of [null, "", "nonsense", "{}", '[{"field":1}]', "[null]"]) expect(readFilters(text)).toEqual([]);
    expect(readFilters('[{"field":"price","op":"gt","value":"5"}]')).toEqual([{ field: "price", op: "gt", value: "5" }]);
  });
});
