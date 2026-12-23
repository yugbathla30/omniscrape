import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { toast } from "sonner";
import { ErrorNote, Field } from "@/components/bits";
import { Wordmark } from "@/components/shell";
import { Stages } from "@/pages/auth-stages";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, ApiError } from "@/lib/api";
import { keys } from "@/lib/keys";
import type { AuthStatus } from "@/lib/types";

const MIN_PASSWORD = 10;

export function AuthPage({ status }: { status: AuthStatus }) {
  const [registering, setRegistering] = useState(false);
  const setup = status.setup_required;
  const create = setup || (registering && status.registration_open);
  const client = useQueryClient();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);

  const enter = useMutation({
    mutationFn: () => (create ? api.auth.register({ email: email.trim(), password, display_name: name.trim() }) : api.auth.login({ email: email.trim(), password })),
    onSuccess: (user) => {
      // Nothing of an earlier visitor may stay, except the one query that the page itself is watching. Removing that one too would
      // cut the page off from its own answer, and it would go on showing this form.
      client.removeQueries({ predicate: (query) => query.queryKey[0] !== keys.auth[0] });
      client.setQueryData<AuthStatus>(keys.auth, { ...status, setup_required: false, user });
    },
    onError: (error) => {
      if (!setup || !(error instanceof ApiError) || error.status !== 403) return;
      toast.info("This server already has an account. Sign in with it.");
      void client.invalidateQueries({ queryKey: keys.auth });
    },
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const short = create && password.length < MIN_PASSWORD;
    setPasswordError(short ? `Use at least ${MIN_PASSWORD} characters` : null);
    if (!short) enter.mutate();
  };

  return (
    <main className="grid min-h-dvh lg:grid-cols-[minmax(0,1fr)_minmax(26rem,32rem)]">
      <title>{create ? "Create an account | Omniscrape" : "Sign in | Omniscrape"}</title>
      <div className="flex min-w-0 flex-col justify-between gap-8 px-5 pt-6 sm:px-10 lg:gap-6 lg:pt-10 lg:pr-0 lg:pl-12">
        <div className="space-y-6 lg:space-y-8">
          <Wordmark />
          <h1 className="max-w-[17ch] text-[clamp(2rem,4.6vw,4.25rem)] leading-[1.02] tracking-[-0.03em]">Say what you want from a website. Get it as a table.</h1>
        </div>
        <Stages className="-mx-5 sm:-mx-10 lg:mx-0 lg:h-[46vh] lg:min-h-80" />
      </div>
      <div className="flex flex-col justify-center bg-well px-5 py-10 sm:px-10 lg:px-12">
        <form onSubmit={submit} className="w-full max-w-md space-y-5" aria-labelledby="auth-title">
          <div className="space-y-1">
            <h2 id="auth-title" className="text-2xl">
              {setup ? "Create the first account" : create ? "Create an account" : "Sign in"}
            </h2>
            {setup ? <p className="text-fg-2">This account manages the installation. It is stored on this server only.</p> : null}
          </div>
          {create ? (
            <Field id="name" label="Your name">
              <Input id="name" autoComplete="name" maxLength={120} value={name} onChange={(event) => setName(event.target.value)} />
            </Field>
          ) : null}
          <Field id="email" label="Email">
            <Input id="email" type="email" required autoComplete="username" autoFocus maxLength={320} value={email} onChange={(event) => setEmail(event.target.value)} />
          </Field>
          <Field id="password" label="Password" hint={create ? `At least ${MIN_PASSWORD} characters` : undefined} error={passwordError}>
            <Input
              id="password"
              type="password"
              required
              maxLength={200}
              autoComplete={create ? "new-password" : "current-password"}
              value={password}
              aria-invalid={passwordError ? true : undefined}
              aria-describedby={create ? "password-note" : undefined}
              onChange={(event) => setPassword(event.target.value)}
            />
          </Field>
          {enter.isError ? <ErrorNote error={enter.error} /> : null}
          <Button type="submit" size="lg" className="w-full" disabled={enter.isPending}>
            {create ? (enter.isPending ? "Creating account" : "Create account") : enter.isPending ? "Signing in" : "Sign in"}
          </Button>
          {!setup && status.registration_open ? (
            <p className="text-fg-2">
              {registering ? "Already have an account? " : "New here? "}
              <button
                type="button"
                className="link"
                onClick={() => {
                  setRegistering((on) => !on);
                  setPasswordError(null);
                  enter.reset();
                }}
              >
                {registering ? "Sign in" : "Create an account"}
              </button>
            </p>
          ) : null}
        </form>
      </div>
    </main>
  );
}
