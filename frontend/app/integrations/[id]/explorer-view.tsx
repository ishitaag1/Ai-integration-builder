"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import {
  ArrowRight,
  FileJson,
  KeyRound,
  Layers3,
  Loader2,
  RefreshCw,
  Search,
  ShieldAlert,
  Timer,
} from "lucide-react";
import { toast } from "sonner";

import { EmptyState, ErrorAlert, KeyValue, MethodBadge, Mono, SectionTitle } from "@/components/common";
import { StageTimeline } from "@/components/stage-timeline";
import { ToneBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Skeleton } from "@/components/ui/skeleton";
import { api, call, callOrNull, type ApiSpec, type EndpointSpec } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

import { EndpointDialog } from "./endpoint-dialog";
import { useIntegration } from "./integration-context";

const GAP_TONE = { blocking: "danger", warning: "warning", info: "neutral" } as const;

export function ExplorerView() {
  const { id, integration, busy, refresh } = useIntegration();
  const analyzing = integration.status === "analyzing";
  const analysis = useApi(
    `analysis:${id}`,
    () =>
      call(
        api.GET("/api/integrations/{integration_id}/analysis", {
          params: { path: { integration_id: id } },
        }),
      ),
    { refreshInterval: analyzing ? 1500 : 0 },
  );
  const spec = useApi(
    analyzing ? null : `spec:${id}:${integration.updated_at}`,
    () =>
      callOrNull(
        api.GET("/api/integrations/{integration_id}/spec", {
          params: { path: { integration_id: id }, query: { view: "summary" } },
        }),
      ),
  );
  const [starting, setStarting] = useState(false);

  async function reanalyze() {
    setStarting(true);
    try {
      await call(
        api.POST("/api/integrations/{integration_id}/analyze", {
          params: { path: { integration_id: id } },
        }),
      );
      await refresh();
      await analysis.mutate();
      toast.success("Analysis started");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Could not start the analysis");
    } finally {
      setStarting(false);
    }
  }

  const run = analysis.data?.latest_run;

  return (
    <div className="space-y-6">
      {(analyzing || (run && run.status === "failed") || (!spec.data && !spec.isLoading)) && (
        <Card>
          <CardHeader>
            <CardTitle>Documentation analysis</CardTitle>
            <CardDescription>
              Stage 1 fetches the documentation with SSRF protection; Stage 2 builds a structured
              API specification from it. No AI is used in these stages.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {run ? (
              <StageTimeline stages={run.stages} expected={["doc_extraction", "api_understanding"]} />
            ) : (
              <p className="text-sm text-muted-foreground">Not analyzed yet.</p>
            )}
            {!analyzing && (
              <Button onClick={reanalyze} disabled={starting || busy}>
                {starting ? <Loader2 className="animate-spin" /> : <RefreshCw />}
                {run ? "Analyze again" : "Analyze documentation"}
              </Button>
            )}
          </CardContent>
        </Card>
      )}

      <ErrorAlert error={spec.error} title="Cannot load the API specification" />
      {spec.isLoading && !analyzing && <Skeleton className="h-72" />}
      {spec.data && (
        <SpecView
          spec={spec.data.spec}
          version={spec.data.version}
          createdAt={spec.data.created_at}
          onReanalyze={reanalyze}
          reanalyzeDisabled={starting || busy}
          id={id}
        />
      )}
    </div>
  );
}

function SpecView({
  spec,
  version,
  createdAt,
  onReanalyze,
  reanalyzeDisabled,
  id,
}: {
  spec: ApiSpec;
  version: number;
  createdAt: string;
  onReanalyze: () => void;
  reanalyzeDisabled: boolean;
  id: string;
}) {
  const [resource, setResource] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<EndpointSpec | null>(null);
  const stats = spec.stats;

  const endpoints = useMemo(() => {
    const q = query.trim().toLowerCase();
    return spec.endpoints.filter(
      (e) =>
        (!resource || e.resource === resource) &&
        (!q ||
          e.path.toLowerCase().includes(q) ||
          (e.summary ?? "").toLowerCase().includes(q) ||
          e.id.toLowerCase().includes(q)),
    );
  }, [spec.endpoints, resource, query]);

  return (
    <div className="space-y-6">
      <SectionTitle
        description={`Specification version ${version}, extracted ${dateTime(createdAt)} by ${spec.extraction_method.replaceAll("_", " ")}.`}
        actions={
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={onReanalyze} disabled={reanalyzeDisabled}>
              <RefreshCw /> Analyze again
            </Button>
            <Button size="sm" asChild>
              <Link href={`/integrations/${id}/configure`}>
                Configure integration <ArrowRight />
              </Link>
            </Button>
          </div>
        }
      >
        {spec.api_title ?? "API"} {spec.api_version && <span className="text-muted-foreground">v{spec.api_version}</span>}
      </SectionTitle>

      <div className="grid gap-4 sm:grid-cols-3 lg:grid-cols-5">
        {[
          ["Endpoints", stats.endpoint_count],
          ["Read-only", stats.read_endpoint_count],
          ["Write", stats.write_endpoint_count],
          ["Paginated", stats.paginated_endpoint_count],
          ["Resources", stats.resource_count],
        ].map(([label, value]) => (
          <Card key={label as string} className="py-4">
            <CardContent className="px-4">
              <p className="text-xs text-muted-foreground">{label}</p>
              <p className="text-2xl font-semibold tabular-nums">{value}</p>
            </CardContent>
          </Card>
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <KeyRound className="size-4" /> Authentication
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            {spec.auth_schemes.length === 0 && (
              <p className="text-sm text-muted-foreground">No authentication scheme documented.</p>
            )}
            {spec.auth_schemes.map((a) => (
              <div key={a.name} className="space-y-1 rounded-lg border p-3">
                <div className="flex items-center justify-between gap-2">
                  <Mono>{a.name}</Mono>
                  <ToneBadge tone="info">
                    {a.type}
                    {a.scheme ? ` · ${a.scheme}` : ""}
                  </ToneBadge>
                </div>
                {a.description && (
                  <p className="line-clamp-3 text-xs text-muted-foreground">{a.description}</p>
                )}
                <p className="text-xs text-muted-foreground">Used by {a.used_by_endpoints} endpoints</p>
              </div>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <FileJson className="size-4" /> Sources and base URLs
            </CardTitle>
          </CardHeader>
          <CardContent>
            <dl className="space-y-3">
              {spec.base_urls.map((b) => (
                <KeyValue key={b.url} label="Base URL">
                  <Mono>{b.url}</Mono>
                </KeyValue>
              ))}
              {spec.spec_sources.map((s) => (
                <KeyValue key={s.url} label={`OpenAPI ${s.spec_version} (${s.format})`}>
                  <a href={s.url} target="_blank" rel="noreferrer noopener" className="text-primary hover:underline">
                    {s.url}
                  </a>
                </KeyValue>
              ))}
            </dl>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <Timer className="size-4" /> Rate limits
            </CardTitle>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            {spec.rate_limits.documented ? (
              <>
                <p>
                  Documented. Status codes:{" "}
                  {spec.rate_limits.status_codes.map((c) => <Mono key={c} className="mr-1">{c}</Mono>)}
                </p>
                {spec.rate_limits.headers.length > 0 && (
                  <p className="text-muted-foreground">
                    Headers:{" "}
                    {spec.rate_limits.headers.map((h) => (
                      <Mono key={h} className="mr-1">
                        {h}
                      </Mono>
                    ))}
                  </p>
                )}
              </>
            ) : (
              <p className="text-muted-foreground">Not documented. The client backs off on HTTP 429.</p>
            )}
          </CardContent>
        </Card>
      </div>

      {spec.gaps.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldAlert className="size-4" /> Documentation gaps ({spec.gaps.length})
            </CardTitle>
            <CardDescription>
              Where the documentation is silent or inconsistent. These are never filled in by guessing.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="space-y-2">
              {spec.gaps.map((g) => (
                <li key={g.id} className="flex flex-wrap items-start gap-2 text-sm">
                  <ToneBadge tone={GAP_TONE[g.severity]}>{g.severity}</ToneBadge>
                  <span className="text-muted-foreground">{g.category}</span>
                  <span className="min-w-0 flex-1">{g.message}</span>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base">
            <Layers3 className="size-4" /> Resources and endpoints
          </CardTitle>
          <CardDescription>Open an endpoint for its parameters, response fields and pagination.</CardDescription>
        </CardHeader>
        <CardContent>
          <div className="grid gap-4 lg:grid-cols-[240px_1fr]">
            <ScrollArea className="h-[480px] rounded-lg border">
              <div className="p-1">
                <ResourceButton active={!resource} onClick={() => setResource(null)} label="All resources" count={spec.endpoints.length} />
                {spec.resources.map((r) => (
                  <ResourceButton
                    key={r.name}
                    active={resource === r.name}
                    onClick={() => setResource(r.name)}
                    label={r.name}
                    count={r.endpoint_ids.length}
                  />
                ))}
              </div>
            </ScrollArea>
            <div className="min-w-0 space-y-3">
              <div className="relative">
                <Search className="absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
                <Input
                  className="pl-8"
                  placeholder="Filter by path, summary or id"
                  value={query}
                  onChange={(e) => setQuery(e.target.value)}
                />
              </div>
              <ScrollArea className="h-[428px] rounded-lg border">
                {endpoints.length === 0 ? (
                  <div className="p-6">
                    <EmptyState title="No matching endpoints" />
                  </div>
                ) : (
                  <ul className="divide-y">
                    {endpoints.map((e) => (
                      <li key={e.id}>
                        <button
                          type="button"
                          onClick={() => setSelected(e)}
                          className="flex w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-muted/60"
                        >
                          <MethodBadge method={e.method} />
                          <span className="min-w-0 flex-1">
                            <span className="block truncate font-mono text-[13px]">{e.path}</span>
                            <span className="block truncate text-xs text-muted-foreground">
                              {e.summary ?? e.id}
                            </span>
                          </span>
                          <span className="flex shrink-0 gap-1">
                            {e.pagination && <ToneBadge tone="info" className="h-5 text-[11px]">paginated</ToneBadge>}
                            {!e.read_only && <ToneBadge tone="warning" className="h-5 text-[11px]">write</ToneBadge>}
                            {e.deprecated && <ToneBadge tone="neutral" className="h-5 text-[11px]">deprecated</ToneBadge>}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </ScrollArea>
            </div>
          </div>
        </CardContent>
      </Card>

      <EndpointDialog
        integrationId={id}
        endpoint={selected}
        authSchemes={spec.auth_schemes.map((a) => a.name)}
        onClose={() => setSelected(null)}
      />
    </div>
  );
}

function ResourceButton({
  active,
  onClick,
  label,
  count,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  count: number;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "flex w-full items-center justify-between gap-2 rounded-md px-2.5 py-1.5 text-left text-sm hover:bg-muted",
        active && "bg-muted font-medium",
      )}
    >
      <span className="truncate">{label}</span>
      <span className="text-xs text-muted-foreground tabular-nums">{count}</span>
    </button>
  );
}
