import {
  BanIcon, BotOffIcon, CircleAlertIcon, CircleCheckIcon, ClockIcon, CreditCardIcon, FileWarningIcon, GlobeIcon, LockIcon, UnplugIcon, type LucideIcon,
} from "lucide-react";
import type { Tone } from "@/lib/labels";
import type { SourceAccess, SourceNeed, SourceOut, Verdict } from "@/lib/types";

export const VERDICTS: Record<Verdict, { label: string; icon: LucideIcon; tone: Tone }> = {
  open: { label: "Open", icon: CircleCheckIcon, tone: "ok" },
  needs_browser: { label: "Open, needs a browser", icon: GlobeIcon, tone: "ok" },
  robots: { label: "Closed by robots.txt", icon: BanIcon, tone: "warn" },
  bot_check: { label: "Checks for bots", icon: BotOffIcon, tone: "warn" },
  sign_in: { label: "Needs a sign-in", icon: LockIcon, tone: "warn" },
  paywall: { label: "Behind a paywall", icon: CreditCardIcon, tone: "warn" },
  refused: { label: "Refuses bots", icon: BanIcon, tone: "warn" },
  rate_limited: { label: "Asks for a pause", icon: ClockIcon, tone: "warn" },
  not_found: { label: "Page not found", icon: FileWarningIcon, tone: "bad" },
  unreachable: { label: "Not reachable", icon: UnplugIcon, tone: "bad" },
  failed: { label: "Not readable", icon: CircleAlertIcon, tone: "bad" },
};

export interface SourceGroup {
  id: string;
  title: string;
  note: string;
  access: SourceAccess[];
}

export const GROUPS: SourceGroup[] = [
  { id: "data", title: "Open data and APIs", note: "Made for programs. Start here.", access: ["open", "api_key"] },
  { id: "feeds", title: "Public feeds", note: "Headlines, summaries and links that the publisher offers to readers and programs.", access: ["feed"] },
  { id: "pages", title: "Public pages", note: "No official feed or API that we know of. Read the site's terms before you crawl its pages: many market data sites rule out automated collection.", access: ["pages"] },
  { id: "closed", title: "Not for automated collection", note: "The terms rule it out, or the useful part is behind a customer login. Use the official route instead.", access: ["licensed", "account"] },
];

/** The address that a check should try: what a crawl would really use. */
export function routeOf(source: SourceOut): string {
  return source.presets[0]?.config.start_urls?.[0] ?? source.homepage;
}

export function credentialLink(source: SourceOut, need: SourceNeed): string {
  const query = new URLSearchParams({ name: source.name, domain: need.domain ?? "", scheme: need.scheme ?? "bearer" });
  if (need.name) query.set("header", need.name);
  return `/settings/credentials?${query.toString()}`;
}
