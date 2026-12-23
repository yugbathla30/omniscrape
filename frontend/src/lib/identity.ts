/** The last identity used, kept in this browser so it doesn't have to be typed for every crawl. */
const KEY = "omni.identity";

export function savedIdentity(): string {
  try {
    return localStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
}

export function saveIdentity(value: string): void {
  try {
    localStorage.setItem(KEY, value);
  } catch {
    // Private windows may refuse storage. The field just starts empty next time.
  }
}
