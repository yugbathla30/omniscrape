import {
  ActivityIcon, BotIcon, BracesIcon, ChevronsUpDownIcon, DownloadIcon, EllipsisIcon, LandmarkIcon, LayoutListIcon, LogOutIcon, PlusIcon, ScrollTextIcon,
  SettingsIcon, TableIcon, UnplugIcon, WifiIcon, type LucideIcon,
} from "lucide-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { Link, NavLink, useLocation } from "react-router";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Sheet, SheetClose, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Tooltip } from "@/components/ui/tooltip";
import { api, errorText } from "@/lib/api";
import { useLive } from "@/lib/live/LiveProvider";
import { useUser } from "@/lib/session";
import { cn } from "@/lib/utils";

interface Item {
  to: string;
  label: string;
  icon: LucideIcon;
}

const ITEMS: Item[] = [
  { to: "/", label: "Overview", icon: ActivityIcon },
  { to: "/jobs", label: "Jobs", icon: LayoutListIcon },
  { to: "/bots", label: "Bots", icon: BotIcon },
  { to: "/logs", label: "Logs", icon: ScrollTextIcon },
  { to: "/results", label: "Results", icon: TableIcon },
  { to: "/exports", label: "Exports", icon: DownloadIcon },
  { to: "/sources", label: "Sources", icon: LandmarkIcon },
  { to: "/schemas", label: "Schemas", icon: BracesIcon },
  { to: "/settings", label: "Settings", icon: SettingsIcon },
];

export function Wordmark({ className, markOnly }: { className?: string; markOnly?: boolean }) {
  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <svg viewBox="4 5 24 22" className="h-6 w-6.5 shrink-0" aria-hidden>
        <path className="fill-salmon" d="M4 13h4v7H4z" />
        <path className="fill-sand" d="M9 9h4v14H9z" />
        <path className="fill-wheat" d="M14 5h4v22h-4z" />
        <path className="fill-steel" d="M19 10h4v14h-4z" />
        <path className="fill-cerulean" d="M24 12h4v7h-4z" />
      </svg>
      <span className={cn("font-display text-xl font-semibold tracking-tight", markOnly && "sr-only")}>Omniscrape</span>
    </span>
  );
}

const CONNECTION = {
  open: { icon: WifiIcon, label: "Live", tone: "text-sky", help: "Updates arrive as they happen" },
  connecting: { icon: WifiIcon, label: "Connecting", tone: "text-fg-3", help: "Opening the live connection" },
  waiting: { icon: UnplugIcon, label: "Reconnecting", tone: "text-warn", help: "The live connection dropped. Numbers may be out of date until it returns. Select to retry now." },
  closed: { icon: UnplugIcon, label: "Offline", tone: "text-fg-3", help: "The live connection is closed" },
} as const;

function Connection({ iconOnly }: { iconOnly?: boolean }) {
  const { state, reconnect } = useLive();
  const { icon: Icon, label, tone, help } = CONNECTION[state];
  return (
    <Tooltip label={help} side="top">
      <button type="button" onClick={reconnect} className="inline-flex h-7 items-center gap-1.5 rounded-sm px-1.5 pointer-coarse:h-11 pointer-coarse:min-w-11 text-sm text-fg-2 hover:text-fg" aria-live="polite">
        <Icon className={cn("size-4", tone)} aria-hidden />
        <span className={cn(iconOnly && state === "open" && "sr-only")}>{label}</span>
      </button>
    </Tooltip>
  );
}

function AccountMenu({ compact }: { compact?: boolean }) {
  const user = useUser();
  const client = useQueryClient();
  const signOut = useMutation({
    mutationFn: api.auth.logout,
    onSuccess: () => {
      client.clear();
      window.location.assign("/");
    },
    onError: (error) => toast.error(errorText(error)),
  });
  if (!user) return null;
  const name = user.display_name || user.email;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className={cn("flex min-w-0 items-center gap-2 rounded-md text-left text-sm hover:bg-panel pointer-coarse:min-h-11 pointer-coarse:min-w-11 pointer-coarse:justify-center", compact ? "p-1" : "w-full px-2 py-1.5")} aria-label={`Account: ${name}`}>
          <span className="flex size-7 shrink-0 items-center justify-center rounded-full bg-lift font-semibold" aria-hidden>
            {name.charAt(0).toUpperCase()}
          </span>
          {compact ? null : (
            <>
              <span className="min-w-0 flex-1 truncate">{name}</span>
              <ChevronsUpDownIcon className="size-4 shrink-0 text-fg-3" aria-hidden />
            </>
          )}
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" side="top" className="w-60">
        <DropdownMenuLabel>
          <span className="block truncate text-fg">{user.email}</span>
          {user.role === "admin" ? "Administrator" : "Member"}
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => signOut.mutate()}>
          <LogOutIcon /> Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

const railLink = "flex flex-col items-center gap-1 rounded-md px-1 py-2 text-xs transition-colors duration-150 xl:flex-row xl:gap-3 xl:px-3 xl:py-2 xl:text-base";

function SideNav() {
  return (
    <aside className="sticky top-0 hidden h-dvh w-20 shrink-0 flex-col bg-well px-2 py-5 md:flex xl:w-60 xl:px-4">
      <Link to="/" className="mb-6 flex justify-center rounded-md py-1 xl:justify-start xl:px-2" aria-label="Omniscrape, overview">
        <Wordmark markOnly className="xl:hidden" />
        <Wordmark className="hidden xl:inline-flex" />
      </Link>
      <Button asChild className="mb-5 h-auto flex-col gap-0.5 px-1 py-2 text-xs xl:h-11 xl:flex-row xl:gap-1.5 xl:text-base">
        <Link to="/new" aria-label="New crawl">
          <PlusIcon /> <span className="xl:hidden">New</span>
          <span className="hidden xl:inline">New crawl</span>
        </Link>
      </Button>
      <nav aria-label="Main" className="min-h-0 flex-1 space-y-0.5 overflow-y-auto">
        {ITEMS.map(({ to, label, icon: Icon }) => (
          <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => cn(railLink, isActive ? "bg-cerulean font-medium text-ink" : "text-fg-2 hover:bg-panel hover:text-fg")}>
            <Icon className="size-4.5 shrink-0" aria-hidden />
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="flex flex-col items-center gap-2 pt-3 xl:items-stretch">
        <div className="xl:px-1">
          <span className="xl:hidden">
            <Connection iconOnly />
          </span>
          <span className="hidden xl:inline">
            <Connection />
          </span>
        </div>
        <div className="xl:hidden">
          <AccountMenu compact />
        </div>
        <div className="hidden xl:block">
          <AccountMenu />
        </div>
      </div>
    </aside>
  );
}

const TAB_ITEMS = ["/", "/jobs", "/bots"];

function TabBar() {
  const [open, setOpen] = useState(false);
  const { pathname } = useLocation();
  const rest = ITEMS.filter((item) => !TAB_ITEMS.includes(item.to));
  const inRest = rest.some((item) => pathname.startsWith(item.to));
  const tab = (active: boolean) => cn("flex flex-1 flex-col items-center gap-0.5 py-1.5 text-xs", active ? "font-medium text-fg" : "text-fg-2");
  const [overview, jobs, bots] = ITEMS as [Item, Item, Item];
  const link = ({ to, label, icon: Icon }: Item) => (
    <NavLink key={to} to={to} end={to === "/"} className={({ isActive }) => tab(isActive)}>
      {({ isActive }) => (
        <>
          <span className={cn("flex h-7 w-12 items-center justify-center rounded-full transition-colors duration-150", isActive && "bg-cerulean text-ink")}>
            <Icon className="size-5" aria-hidden />
          </span>
          {label}
        </>
      )}
    </NavLink>
  );
  return (
    <nav aria-label="Main" className="fixed inset-x-0 bottom-0 z-30 flex items-stretch border-t border-line bg-well pb-[env(safe-area-inset-bottom)] md:hidden">
      {link(overview)}
      {link(jobs)}
      <NavLink to="/new" className={({ isActive }) => tab(isActive)}>
        <span className="flex h-7 w-12 items-center justify-center rounded-full bg-primary text-primary-foreground">
          <PlusIcon className="size-4" aria-hidden />
        </span>
        New crawl
      </NavLink>
      {link(bots)}
      <button type="button" className={tab(inRest)} onClick={() => setOpen(true)}>
        <span className={cn("flex h-7 w-12 items-center justify-center rounded-full", inRest && "bg-cerulean text-ink")}>
          <EllipsisIcon className="size-5" aria-hidden />
        </span>
        More
      </button>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent side="bottom" aria-describedby={undefined}>
          <SheetHeader>
            <SheetTitle>More</SheetTitle>
          </SheetHeader>
          <div className="grid gap-1 p-3 pb-6">
            {rest.map(({ to, label, icon: Icon }) => (
              <SheetClose asChild key={to}>
                <NavLink to={to} className={({ isActive }) => cn("flex items-center gap-3 rounded-md px-3 py-3 text-lg", isActive ? "bg-cerulean font-medium text-ink" : "hover:bg-lift")}>
                  <Icon className="size-5" aria-hidden />
                  {label}
                </NavLink>
              </SheetClose>
            ))}
          </div>
        </SheetContent>
      </Sheet>
    </nav>
  );
}

export function Shell({ children }: { children: ReactNode }) {
  return (
    <div className="flex min-h-dvh">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-primary focus:px-3 focus:py-2 focus:text-primary-foreground">
        Skip to content
      </a>
      <SideNav />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center justify-between bg-well px-4 md:hidden">
          <Link to="/" className="flex" aria-label="Omniscrape, overview">
            <Wordmark />
          </Link>
          <div className="flex items-center gap-1">
            <Connection />
            <AccountMenu compact />
          </div>
        </header>
        <main id="main" tabIndex={-1} className="mx-auto w-full max-w-[104rem] min-w-0 flex-1 px-4 pt-7 pb-28 outline-none md:px-8 md:pt-9 md:pb-16 xl:px-10">
          {children}
        </main>
      </div>
      <TabBar />
    </div>
  );
}
