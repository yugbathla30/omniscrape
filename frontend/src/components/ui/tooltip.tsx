import { Tooltip as TooltipPrimitive } from "radix-ui";
import type { ComponentProps, ReactNode } from "react";
import { cn } from "@/lib/utils";

const TooltipProvider = TooltipPrimitive.Provider;

/** Names an icon-only control, or adds a detail that is also reachable another way. */
function Tooltip({ label, children, side = "top", className, ...props }: { label: ReactNode; children: ReactNode; className?: string } & Pick<ComponentProps<typeof TooltipPrimitive.Content>, "side">) {
  return (
    <TooltipPrimitive.Root>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          data-slot="tooltip-content"
          side={side}
          sideOffset={6}
          collisionPadding={8}
          className={cn("z-50 max-w-72 rounded-sm bg-fg px-2 py-1 text-xs text-ground data-[state=delayed-open]:animate-in data-[state=delayed-open]:fade-in-0", className)}
          {...props}
        >
          {label}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}

export { Tooltip, TooltipProvider };
