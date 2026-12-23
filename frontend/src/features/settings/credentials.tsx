import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlusIcon, Trash2Icon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { toast } from "sonner";
import { EmptyState, ErrorNote, Field, LoadingRows, SectionTitle } from "@/components/bits";
import { Confirm } from "@/components/confirm";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogBody, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { api, errorText } from "@/lib/api";
import { formatDateTime } from "@/lib/format";
import { keys } from "@/lib/keys";
import type { CredentialScheme } from "@/lib/types";

const SCHEMES: Record<CredentialScheme, { label: string; hint: string }> = {
  bearer: { label: "Bearer token", hint: "Sent as Authorization: Bearer" },
  basic: { label: "User name and password", hint: "HTTP basic authentication" },
  header: { label: "Custom header", hint: "Such as an API key header" },
  query: { label: "Key in the address", hint: "Added to each request as a URL parameter. Never shown in logs or results" },
};

export function CredentialSettings() {
  const client = useQueryClient();
  const credentials = useQuery({ queryKey: keys.credentials, queryFn: ({ signal }) => api.credentials.list(signal) });
  const [params, setParams] = useSearchParams();
  const [adding, setAdding] = useState(params.has("domain"));
  const close = () => {
    setAdding(false);
    if (params.size) setParams({}, { replace: true });
  };
  const remove = useMutation({
    mutationFn: api.credentials.remove,
    onSuccess: () => {
      toast.success("Credential deleted");
      void client.invalidateQueries({ queryKey: keys.credentials });
    },
    onError: (error) => toast.error(errorText(error)),
  });
  const add = (
    <Button variant={credentials.data?.total ? "secondary" : "default"} size="sm" onClick={() => setAdding(true)}>
      <PlusIcon /> Add a credential
    </Button>
  );
  return (
    <section>
      <SectionTitle aside={credentials.data?.total ? add : null}>Credentials</SectionTitle>
      <p className="max-w-[70ch] pb-3 text-fg-2">Access you already have to an API or site. Secrets are encrypted, never shown again, and only sent to the domain you set.</p>
      {credentials.isPending ? (
        <LoadingRows rows={3} />
      ) : credentials.isError ? (
        <ErrorNote error={credentials.error} onRetry={() => void credentials.refetch()} />
      ) : credentials.data.items.length ? (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Name</TableHead>
              <TableHead>Sent to</TableHead>
              <TableHead>Kind</TableHead>
              <TableHead>Added</TableHead>
              <TableHead>Last used</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {credentials.data.items.map((item) => (
              <TableRow key={item.id}>
                <TableCell className="font-medium break-words">{item.name}</TableCell>
                <TableCell>{item.domain}</TableCell>
                <TableCell>
                  {SCHEMES[item.scheme]?.label ?? item.scheme}
                  {item.scheme === "header" || item.scheme === "query" ? <span className="block text-sm text-fg-2">{item.header_name}</span> : null}
                </TableCell>
                <TableCell className="whitespace-nowrap">{formatDateTime(item.created_at)}</TableCell>
                <TableCell className="whitespace-nowrap">{item.last_used_at ? formatDateTime(item.last_used_at) : "Never"}</TableCell>
                <TableCell className="text-right">
                  <Confirm
                    title={`Delete ${item.name}?`}
                    action="Delete credential"
                    onConfirm={() => remove.mutate(item.id)}
                    trigger={
                      <Button variant="ghost" size="icon-xs" aria-label={`Delete ${item.name}`}>
                        <Trash2Icon className="size-3.5" />
                      </Button>
                    }
                  >
                    Jobs set up to use it will be refused by the site.
                  </Confirm>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : (
        <EmptyState title="No credentials saved" action={add} className="py-4">
          Public pages don&apos;t need one.
        </EmptyState>
      )}
      <Dialog open={adding} onOpenChange={(open) => (open ? setAdding(true) : close())}>
        <DialogContent>{adding ? <CredentialForm onDone={close} /> : null}</DialogContent>
      </Dialog>
    </section>
  );
}

function CredentialForm({ onDone }: { onDone: () => void }) {
  const client = useQueryClient();
  const [params] = useSearchParams(); // the source catalog fills in what it knows
  const asked = params.get("scheme");
  const [name, setName] = useState(params.get("name") ?? "");
  const [domain, setDomain] = useState(params.get("domain") ?? "");
  const [scheme, setScheme] = useState<CredentialScheme>(asked && asked in SCHEMES ? (asked as CredentialScheme) : "bearer");
  const [header, setHeader] = useState(params.get("header") ?? "X-API-Key");
  const [user, setUser] = useState("");
  const [secret, setSecret] = useState("");
  const [authorized, setAuthorized] = useState(false);

  const named = scheme === "header" || scheme === "query";

  const save = useMutation({
    mutationFn: () =>
      api.credentials.create({
        name: name.trim(),
        domain: domain.trim().replace(/^https?:\/\//i, "").replace(/\/.*$/, ""),
        scheme,
        header_name: named ? header.trim() : "Authorization",
        secret: scheme === "basic" ? `${user}:${secret}` : secret,
        authorized: true,
      }),
    onSuccess: (created) => {
      void client.invalidateQueries({ queryKey: keys.credentials });
      toast.success(`Saved ${created.name}`);
      onDone();
    },
  });
  const complete = name.trim() && domain.trim() && secret && authorized && (!named || header.trim()) && (scheme !== "basic" || user);

  return (
    <form
      className="flex min-h-0 flex-col"
      onSubmit={(event: FormEvent) => {
        event.preventDefault();
        if (complete) save.mutate();
      }}
    >
      <DialogHeader>
        <DialogTitle>Add a credential</DialogTitle>
        <DialogDescription>For a site or API that has given you access.</DialogDescription>
      </DialogHeader>
      <DialogBody>
        <Field id="credential-name" label="Name">
          <Input id="credential-name" autoFocus value={name} maxLength={120} onChange={(event) => setName(event.target.value)} />
        </Field>
        <Field id="credential-domain" label="Domain" hint="Sent to this domain and its subdomains only">
          <Input id="credential-domain" value={domain} maxLength={255} placeholder="api.example.com" spellCheck={false} onChange={(event) => setDomain(event.target.value)} />
        </Field>
        <Field id="credential-scheme" label="Kind" hint={SCHEMES[scheme].hint}>
          <Select value={scheme} onValueChange={(value) => setScheme(value as CredentialScheme)}>
            <SelectTrigger id="credential-scheme">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(Object.keys(SCHEMES) as CredentialScheme[]).map((item) => (
                <SelectItem key={item} value={item}>
                  {SCHEMES[item].label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </Field>
        {named ? (
          <Field id="credential-header" label={scheme === "query" ? "Parameter name" : "Header name"}>
            <Input id="credential-header" value={header} maxLength={120} pattern="[A-Za-z0-9_\-]+" spellCheck={false} onChange={(event) => setHeader(event.target.value)} />
          </Field>
        ) : null}
        {scheme === "basic" ? (
          <Field id="credential-user" label="User name">
            <Input id="credential-user" value={user} autoComplete="off" spellCheck={false} onChange={(event) => setUser(event.target.value)} />
          </Field>
        ) : null}
        <Field id="credential-secret" label={scheme === "basic" ? "Password" : scheme === "bearer" ? "Token" : "Value"}>
          <Input id="credential-secret" type="password" autoComplete="new-password" value={secret} maxLength={8000} onChange={(event) => setSecret(event.target.value)} />
        </Field>
        <div className="flex items-start gap-2.5">
          <Checkbox id="credential-authorized" className="mt-0.5" checked={authorized} onCheckedChange={(on) => setAuthorized(on === true)} />
          <Label htmlFor="credential-authorized" className="text-base font-normal">
            I am authorized to use this access for automated collection, and the site&apos;s terms allow it.
          </Label>
        </div>
        {save.isError ? <ErrorNote error={save.error} /> : null}
      </DialogBody>
      <DialogFooter>
        <Button variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="submit" disabled={!complete || save.isPending}>
          Save credential
        </Button>
      </DialogFooter>
    </form>
  );
}
