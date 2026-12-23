import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

function Input({ className, type, ...props }: ComponentProps<"input">) {
  return (
    <input
      type={type}
      data-slot="input"
      className={cn(
        "h-10 w-full pointer-coarse:h-11 pointer-coarse:text-[16px] min-w-0 rounded-md border border-input bg-well px-3 text-base transition-colors duration-150 hover:border-fg-3 text-foreground placeholder:text-fg-3 focus-visible:border-ring focus-visible:outline-1 focus-visible:outline-offset-0 disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:border-bad",
        className,
      )}
      {...props}
    />
  );
}

export { Input };
