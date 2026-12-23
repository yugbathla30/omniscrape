import { describe, expect, it } from "vitest";
import { parseUrls, safeHttpUrl } from "@/lib/url";

describe("safeHttpUrl", () => {
  it.each(["javascript:alert(1)", " JavaScript:alert(1)", "data:text/html,x", "vbscript:x", "//evil.example", "file:///etc/passwd", "java\nscript:alert(1)", "", null, 42])("never links %o", (value) => {
    expect(safeHttpUrl(value)).toBeNull();
  });
  it("keeps ordinary addresses", () => {
    expect(safeHttpUrl(" https://example.com/a?b=1 ")).toBe("https://example.com/a?b=1");
  });
});

describe("parseUrls", () => {
  it("completes, splits and deduplicates", () => {
    expect(parseUrls("example.com/a, https://example.com/b\nexample.com/a")).toEqual({ urls: ["https://example.com/a", "https://example.com/b"], invalid: [] });
  });
  it("takes machines on the local network", () => {
    expect(parseUrls("http://shop-staging:9000/ shop-staging:9000/jobs localhost:9000 127.0.0.1:8080 [::1]:9000/a")).toEqual({
      urls: ["http://shop-staging:9000/", "http://shop-staging:9000/jobs", "http://localhost:9000", "http://127.0.0.1:8080", "http://[::1]:9000/a"],
      invalid: [],
    });
  });
  it("reports what is not an address", () => {
    expect(parseUrls("hello ftp://x.example localhost:9000").invalid).toEqual(["hello", "ftp://x.example"]);
  });
});
