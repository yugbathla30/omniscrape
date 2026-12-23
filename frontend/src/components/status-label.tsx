import {
  ActivityIcon, BanIcon, CircleAlertIcon, CircleCheckIcon, CircleDashedIcon, ClockIcon, CopyIcon, LoaderIcon, MoonIcon, PauseIcon, PlayIcon,
  SearchIcon, SquareIcon, type LucideIcon,
} from "lucide-react";
import { RECORD_STATUS_LABELS, STATUS_LABELS, TARGET_STATUS_LABELS, type ShownStatus, type Tone } from "@/lib/labels";
import type { RecordStatus, TargetStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

const TONES: Record<Tone, string> = { live: "text-live", ok: "text-ok", warn: "text-warn", bad: "text-bad", quiet: "text-fg-3", plain: "text-fg-2" };
const FILLS: Partial<Record<Tone, string>> = { live: "bg-cerulean", warn: "bg-sand", bad: "bg-salmon" };

/**
 * Colour never carries a status alone: every status is an icon and a word. What is going on right now, or needs somebody, is a filled tag.
 * What is over is plain text, so that a long list of finished jobs stays calm. `flat` keeps even the first kind plain, for dense lists.
 */
export function Status({ icon: Icon, tone, label, className, flat }: { icon: LucideIcon; tone: Tone; label: string; className?: string; flat?: boolean }) {
  const fill = flat ? undefined : FILLS[tone];
  if (fill) {
    return (
      <span className={cn("inline-flex h-6.5 items-center gap-1.5 rounded-sm px-2 text-sm font-medium whitespace-nowrap text-ink", fill, className)}>
        <Icon className="size-3.5 shrink-0" aria-hidden strokeWidth={2.5} />
        {label}
      </span>
    );
  }
  return (
    <span className={cn("inline-flex items-center gap-1.5 whitespace-nowrap", className)}>
      <Icon className={cn("size-4 shrink-0", TONES[tone])} aria-hidden strokeWidth={2.25} />
      <span className={tone === "bad" ? "text-bad" : tone === "quiet" ? "text-fg-2" : "text-fg"}>{label}</span>
    </span>
  );
}

const RUN_ICONS: Record<ShownStatus, LucideIcon> = {
  queued: ClockIcon,
  preparing: SearchIcon,
  starting: LoaderIcon,
  running: ActivityIcon,
  idle: MoonIcon,
  pausing: PauseIcon,
  paused: PauseIcon,
  resuming: PlayIcon,
  stopping: LoaderIcon,
  stopped: SquareIcon,
  completed: CircleCheckIcon,
  failed: CircleAlertIcon,
};

export function StatusLabel({ status, className, flat }: { status: ShownStatus; className?: string; flat?: boolean }) {
  const { label, tone } = STATUS_LABELS[status] ?? { label: status, tone: "plain" as const };
  return <Status icon={RUN_ICONS[status] ?? CircleDashedIcon} tone={tone} label={label} className={className} flat={flat} />;
}

/** The same on a field that already carries the colour. */
export function StatusOnField({ status }: { status: ShownStatus }) {
  const Icon = RUN_ICONS[status] ?? CircleDashedIcon;
  return (
    <span className="flex shrink-0 items-center gap-1.5 text-sm font-medium whitespace-nowrap">
      <Icon className="size-4" aria-hidden strokeWidth={2.25} />
      {STATUS_LABELS[status].label}
    </span>
  );
}

const RECORD_ICONS: Record<RecordStatus, { icon: LucideIcon; tone: Tone }> = {
  valid: { icon: CircleCheckIcon, tone: "ok" },
  invalid: { icon: CircleAlertIcon, tone: "bad" },
  duplicate: { icon: CopyIcon, tone: "quiet" },
  raw: { icon: CircleDashedIcon, tone: "quiet" },
};

export function RecordStatusLabel({ status, className }: { status: RecordStatus; className?: string }) {
  const { icon, tone } = RECORD_ICONS[status] ?? RECORD_ICONS.raw;
  return <Status icon={icon} tone={tone} label={RECORD_STATUS_LABELS[status] ?? status} className={className} flat />;
}

const TARGET_ICONS: Record<TargetStatus, { icon: LucideIcon; tone: Tone }> = {
  pending: { icon: ClockIcon, tone: "quiet" },
  leased: { icon: ActivityIcon, tone: "live" },
  done: { icon: CircleCheckIcon, tone: "ok" },
  failed: { icon: CircleAlertIcon, tone: "bad" },
  skipped: { icon: CircleDashedIcon, tone: "quiet" },
  blocked: { icon: BanIcon, tone: "warn" },
};

export function TargetStatusLabel({ status, className }: { status: TargetStatus; className?: string }) {
  const { icon, tone } = TARGET_ICONS[status] ?? TARGET_ICONS.pending;
  return <Status icon={icon} tone={tone} label={TARGET_STATUS_LABELS[status] ?? status} className={className} flat />;
}
