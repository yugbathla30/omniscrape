import { cva, type VariantProps } from "class-variance-authority";
import { Slot } from "radix-ui";
import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex shrink-0 items-center justify-center gap-1.5 rounded-md font-medium whitespace-nowrap press select-none pointer-coarse:min-h-11 disabled:pointer-events-none disabled:opacity-45 aria-disabled:pointer-events-none aria-disabled:opacity-45 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4",
  {
    variants: {
      variant: {
        default: "bg-primary font-semibold text-primary-foreground hover:bg-wheat-lift",
        secondary: "bg-secondary text-secondary-foreground hover:bg-accent",
        outline: "border border-edge text-foreground hover:bg-accent",
        ghost: "text-fg-2 hover:bg-accent hover:text-foreground",
        destructive: "bg-destructive font-semibold text-ink hover:bg-[#ffaca6]",
        link: "h-auto! px-0! link",
      },
      size: {
        default: "h-10 px-4 text-base",
        sm: "h-8.5 px-3 text-sm",
        xs: "h-7.5 px-2.5 text-xs",
        lg: "h-12 px-6 text-lg",
        icon: "size-10 pointer-coarse:min-w-11",
        "icon-sm": "size-8 pointer-coarse:min-w-11",
        "icon-xs": "size-7 pointer-coarse:min-w-11",
      },
    },
    defaultVariants: { variant: "default", size: "default" },
  },
);

function Button({ className, variant, size, asChild = false, type, ...props }: ComponentProps<"button"> & VariantProps<typeof buttonVariants> & { asChild?: boolean }) {
  const Comp = asChild ? Slot.Root : "button";
  return <Comp data-slot="button" type={asChild ? type : (type ?? "button")} className={cn(buttonVariants({ variant, size, className }))} {...props} />;
}

export { Button, buttonVariants };
