import { CircleAlertIcon, CircleCheckIcon } from "lucide-react";
import { Toaster as Sonner, type ToasterProps } from "sonner";

function Toaster(props: ToasterProps) {
  return (
    <Sonner
      theme="dark"
      position="bottom-right"
      icons={{ success: <CircleCheckIcon className="size-4 text-ok" />, error: <CircleAlertIcon className="size-4 text-bad" /> }}
      toastOptions={{
        classNames: {
          toast: "rounded-lg! border-edge/60! bg-popover! text-fg! shadow-lg! shadow-black/30! font-sans! text-base!",
          description: "text-fg-2!",
          actionButton: "bg-primary! text-primary-foreground! font-semibold! rounded-md!",
        },
      }}
      {...props}
    />
  );
}

export { Toaster };
