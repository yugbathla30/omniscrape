import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ApiError, api } from "@/lib/api";
import { useAuthStatus } from "@/lib/session";
import type { AuthStatus, UserOut } from "@/lib/types";
import { AuthPage } from "./auth";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const yug = { id: "1", email: "yug@example.com", display_name: "Yug", role: "admin" } as UserOut;
let root: Root;
let box: HTMLElement;

/** The same decision as the app's gate: the form until there is a user. */
function Gate() {
  const status = useAuthStatus();
  if (!status.data) return null;
  return status.data.user ? <p>Inside as {status.data.user.display_name}</p> : <AuthPage key={String(status.data.setup_required)} status={status.data} />;
}

const settle = () => act(() => new Promise((done) => setTimeout(done, 20)));

async function open(status: AuthStatus) {
  vi.spyOn(api.auth, "status").mockResolvedValue(status);
  box = document.body.appendChild(document.createElement("div"));
  root = createRoot(box);
  await act(() => {
    root.render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <Gate />
      </QueryClientProvider>,
    );
  });
  await settle();
}

async function send(values: Record<string, string>) {
  await act(() => {
    for (const [id, value] of Object.entries(values)) {
      const input = box.querySelector<HTMLInputElement>(`#${id}`)!;
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }
  });
  await act(() => {
    box.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  });
  await settle();
}

beforeEach(() => vi.restoreAllMocks());
afterEach(() => act(() => root.unmount()));

const EMPTY: AuthStatus = { setup_required: true, registration_open: true, user: null };
const TAKEN: AuthStatus = { setup_required: false, registration_open: false, user: null };

it("goes in after the first account is created", async () => {
  await open(EMPTY);
  const register = vi.spyOn(api.auth, "register").mockResolvedValue(yug);
  await send({ name: "Yug", email: "yug@example.com", password: "a-long-password-1" });
  expect(register).toHaveBeenCalledOnce();
  expect(box.textContent).toBe("Inside as Yug");
});

it("goes in after signing in", async () => {
  await open(TAKEN);
  vi.spyOn(api.auth, "login").mockResolvedValue(yug);
  await send({ email: "yug@example.com", password: "a-long-password-1" });
  expect(box.textContent).toBe("Inside as Yug");
});

it("turns to signing in when somebody else was first", async () => {
  await open(EMPTY);
  vi.spyOn(api.auth, "register").mockRejectedValue(new ApiError(403, "This server already has an account"));
  vi.spyOn(api.auth, "status").mockResolvedValue(TAKEN);
  await send({ name: "Yug", email: "yug@example.com", password: "a-long-password-1" });
  expect(box.querySelector("h2#auth-title")?.textContent).toBe("Sign in");
});
