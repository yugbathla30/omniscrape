import { BracesIcon, CompassIcon, FileTextIcon, GlobeIcon, ImageIcon, ListChecksIcon, NetworkIcon, type LucideIcon } from "lucide-react";
import type { BotType } from "@/lib/types";

const ICONS: Record<BotType, LucideIcon> = {
  discovery: CompassIcon,
  browser: GlobeIcon,
  api: NetworkIcon,
  document: FileTextIcon,
  structured_data: BracesIcon,
  media: ImageIcon,
  validation: ListChecksIcon,
};

export function BotIcon({ type, className }: { type: BotType; className?: string }) {
  const Icon = ICONS[type] ?? CompassIcon;
  return <Icon className={className} aria-hidden />;
}
