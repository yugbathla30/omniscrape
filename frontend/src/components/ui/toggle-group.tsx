import { ToggleGroup as ToggleGroupPrimitive } from "radix-ui";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

function ToggleGroup({ className, ...props }: ComponentProps<typeof ToggleGroupPrimitive.Root>) {
  return <ToggleGroupPrimitive.Root data-slot="toggle-group" className={cn("inline-flex items-center gap-1 rounded-md bg-well p-1", className)} {...props} />;
}

function ToggleGroupItem({ className, ...props }: ComponentProps<typeof ToggleGroupPrimitive.Item>) {
  return (
    <ToggleGroupPrimitive.Item
      data-slot="toggle-group-item"
      className={cn(
        "inline-flex h-8 pointer-coarse:h-10 items-center gap-1.5 rounded-sm px-3 text-sm transition-colors duration-150 whitespace-nowrap text-fg-2 hover:text-fg focus-visible:outline-offset-0 data-[state=on]:bg-cerulean data-[state=on]:font-medium data-[state=on]:text-ink",
        className,
      )}
      {...props}
    />
  );
}

export { ToggleGroup, ToggleGroupItem };
