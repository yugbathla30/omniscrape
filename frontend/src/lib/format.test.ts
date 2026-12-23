import { describe, expect, it } from "vitest";
import { formatBytes, formatDuration, formatPercent, secondsBetween } from "@/lib/format";
import { readFilters } from "@/lib/filters";

describe("formatters", () => {
  it("never rounds an imperfect share up to perfect", () => {
    expect(formatPercent(0.9999)).not.toBe("100%");
    expect(formatPercent(1)).toBe("100%");
    expect(formatPercent(null)).toBe("–");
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
