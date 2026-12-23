import { Progress as ProgressPrimitive } from "radix-ui";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

/** value: 0 to 100, or null while it is not known. */
function Progress({ className, value, indicatorClassName, ...props }: ComponentProps<typeof ProgressPrimitive.Root> & { indicatorClassName?: string }) {
  return (
    <ProgressPrimitive.Root data-slot="progress" value={value ?? null} className={cn("relative h-1.5 w-full overflow-hidden rounded-full bg-well", className)} {...props}>
      <ProgressPrimitive.Indicator
        className={cn("h-full w-full origin-left bg-cerulean transition-transform duration-300", indicatorClassName)}
        style={{ transform: `scaleX(${Math.min(100, Math.max(0, value ?? 0)) / 100})` }}
      />
    </ProgressPrimitive.Root>
  );
}

export { Progress };
