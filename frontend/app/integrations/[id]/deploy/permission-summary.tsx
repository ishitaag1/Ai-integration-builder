import { Globe, KeyRound, ListChecks, UserRoundSearch } from "lucide-react";

import { KeyValue, MethodBadge, Mono } from "@/components/common";
import { ToneBadge } from "@/components/status-badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

export interface Permissions {
  api: string | null;
  base_url: string;
  network_destinations: string[];
  access: string;
  authentication: {
    scheme: string;
    type: string;
    kind: string;
    config_keys: string[];
    credentials_stored_in_release: boolean;
  };
  scopes: { documented: boolean; required: string[]; note: string | null };
  endpoints: { endpoint_id: string; method: string; path: string; read_only: boolean; paginated: boolean }[];
  data_collected: {
    category: string;
    fields: { name: string; source: string; basis: string; likely_personal_data: boolean }[];
  }[];
  personal_data_note: string;
  config_keys: { name: string; secret: boolean; required: boolean }[];
}

export function PermissionSummary({ permissions }: { permissions: Permissions }) {
  const p = permissions;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Permission summary</CardTitle>
        <CardDescription>
          What this integration can do once deployed, from the approved plan and the documentation.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-5">
        <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <KeyValue label="Access">
            <ToneBadge tone={p.access === "read-only" ? "success" : "danger"}>{p.access}</ToneBadge>
          </KeyValue>
          <KeyValue label="Network">
            <span className="inline-flex items-center gap-1">
              <Globe className="size-3.5 text-muted-foreground" />
              {p.network_destinations.join(", ")}
            </span>
          </KeyValue>
          <KeyValue label="Authentication">
            <span className="inline-flex items-center gap-1">
              <KeyRound className="size-3.5 text-muted-foreground" />
              {p.authentication.scheme} ({p.authentication.kind})
            </span>
          </KeyValue>
          <KeyValue label="Credentials">
            {p.authentication.config_keys.map((k) => (
              <Mono key={k} className="mr-1">
                {k}
              </Mono>
            ))}
            <span className="block text-xs text-muted-foreground">
              Read from the environment at runtime; not stored in the release.
            </span>
          </KeyValue>
        </dl>

        <div className="rounded-lg border p-3 text-sm">
          <p className="mb-1 font-medium">OAuth scopes</p>
          {p.scopes.documented ? (
            <div className="flex flex-wrap gap-1">
              {p.scopes.required.map((s) => (
                <Mono key={s}>{s}</Mono>
              ))}
            </div>
          ) : (
            <p className="text-muted-foreground">{p.scopes.note}</p>
          )}
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-2">
            <p className="flex items-center gap-2 text-sm font-medium">
              <ListChecks className="size-4" /> Endpoints called ({p.endpoints.length})
            </p>
            <ul className="divide-y rounded-lg border">
              {p.endpoints.map((e) => (
                <li key={e.endpoint_id} className="flex items-center gap-2 px-3 py-2">
                  <MethodBadge method={e.method} />
                  <span className="min-w-0 flex-1 truncate font-mono text-[12.5px]">{e.path}</span>
                  {e.paginated && <ToneBadge tone="info" className="h-5 text-[11px]">paginated</ToneBadge>}
                </li>
              ))}
            </ul>
          </div>
          <div className="space-y-2">
            <p className="flex items-center gap-2 text-sm font-medium">
              <UserRoundSearch className="size-4" /> Data collected
            </p>
            <div className="space-y-2">
              {p.data_collected.map((d) => (
                <div key={d.category} className="rounded-lg border p-3">
                  <p className="mb-1.5 text-sm font-medium capitalize">{d.category}</p>
                  <div className="flex flex-wrap gap-1.5">
                    {d.fields.map((f) => (
                      <span
                        key={f.name}
                        title={`${f.source} (${f.basis})`}
                        className={
                          f.likely_personal_data
                            ? "rounded border border-amber-300 bg-amber-50 px-1.5 py-0.5 font-mono text-[12px] text-amber-900 dark:border-amber-900 dark:bg-amber-950 dark:text-amber-300"
                            : "rounded border bg-muted/40 px-1.5 py-0.5 font-mono text-[12px]"
                        }
                      >
                        {f.name}
                      </span>
                    ))}
                  </div>
                </div>
              ))}
              <p className="text-xs text-muted-foreground">
                <span className="mr-1 inline-block size-2.5 rounded-sm border border-amber-300 bg-amber-50 align-middle" />
                {p.personal_data_note}
              </p>
            </div>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
