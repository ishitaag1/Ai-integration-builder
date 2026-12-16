"use client";

import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { ArrowLeft, Check, ExternalLink } from "lucide-react";

import { ErrorAlert, PageSkeleton } from "@/components/common";
import { StatusBadge } from "@/components/status-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { api, call, type IntegrationStatus } from "@/lib/api";
import { BUSY, STATUS } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

import { IntegrationContext } from "./integration-context";

const STEPS = [
  { slug: "", label: "API Explorer", hint: "Docs analysis" },
  { slug: "configure", label: "Configuration", hint: "Data and plan" },
  { slug: "code", label: "Code Generation", hint: "Generated files" },
  { slug: "testing", label: "Testing", hint: "Validation and sandbox" },
  { slug: "deploy", label: "Deployment", hint: "Approval and release" },
] as const;

/** Furthest pipeline step an integration has reached (index into STEPS). */
// A failed integration stays at the step whose run failed.
const STEP_OF_RUN: Record<string, number> = {
  analysis: 0,
  planning: 1,
  generation: 2,
  validation: 3,
  testing: 3,
  correction: 3,
};

function reached(status: IntegrationStatus, failedRunKind?: string): number {
  if (status === "failed") return STEP_OF_RUN[failedRunKind ?? ""] ?? 0;
  if (["draft", "analyzing"].includes(status)) return 0;
  if (["analyzed", "configured", "planning", "plan_review"].includes(status)) return 1;
  if (["plan_approved", "generating", "generated"].includes(status)) return 2;
  if (
    ["validating", "validated", "validation_failed", "testing", "test_failed", "correcting"].includes(
      status,
    )
  )
    return 3;
  return 4;
}

export function IntegrationFrame({ children }: { children: React.ReactNode }) {
  const { id } = useParams<{ id: string }>();
  const pathname = usePathname();
  const { data, error, mutate } = useApi(
    `integration:${id}`,
    () =>
      call(api.GET("/api/integrations/{integration_id}", { params: { path: { integration_id: id } } })),
    { refreshInterval: (d) => (d && BUSY.includes(d.status) ? 2000 : 0) },
  );

  const failed = data?.status === "failed";
  const lastRun = useApi(failed ? `last-run:${id}:${data?.updated_at}` : null, () =>
    call(
      api.GET("/api/integrations/{integration_id}/runs", {
        params: { path: { integration_id: id }, query: { limit: 1 } },
      }),
    ),
  );

  if (error) return <ErrorAlert error={error} title="Cannot load this integration" />;
  if (!data) return <PageSkeleton />;

  const busy = BUSY.includes(data.status);
  const step = reached(data.status, lastRun.data?.[0]?.kind);
  const base = `/integrations/${id}`;
  const active = pathname.replace(base, "").replace(/^\//, "").split("/")[0] ?? "";

  return (
    <IntegrationContext.Provider value={{ id, integration: data, busy, refresh: mutate }}>
      <div className="space-y-6">
        <div className="space-y-3">
          <Link
            href="/"
            className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
          >
            <ArrowLeft className="size-3.5" /> All integrations
          </Link>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-3">
                <h1 className="truncate text-2xl font-semibold tracking-tight">{data.name}</h1>
                <StatusBadge status={data.status} />
              </div>
              <a
                href={data.doc_url}
                target="_blank"
                rel="noreferrer noopener"
                className="mt-1 inline-flex max-w-full items-center gap-1 truncate text-sm text-muted-foreground hover:text-foreground"
              >
                {data.app_name ? `${data.app_name} · ` : ""}
                {data.doc_url}
                <ExternalLink className="size-3 shrink-0" />
              </a>
            </div>
          </div>
        </div>

        <nav aria-label="Pipeline steps" className="grid grid-cols-5 gap-1 rounded-xl border bg-card p-1">
          {STEPS.map((s, i) => {
            const isActive = active === s.slug;
            const done = i < step || data.status === "deployed";
            const current = i === step && data.status !== "deployed";
            return (
              <Link
                key={s.slug}
                href={s.slug ? `${base}/${s.slug}` : base}
                aria-current={isActive ? "page" : undefined}
                className={cn(
                  "flex items-center gap-2.5 rounded-lg px-3 py-2 text-left transition-colors hover:bg-muted",
                  isActive && "bg-muted",
                )}
              >
                <span
                  className={cn(
                    "flex size-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold",
                    done && "border-emerald-500 bg-emerald-500 text-white",
                    current && "border-primary bg-primary text-primary-foreground",
                    !done && !current && "text-muted-foreground",
                  )}
                >
                  {done ? <Check className="size-3.5" /> : i + 1}
                </span>
                <span className="hidden min-w-0 lg:block">
                  <span className="block truncate text-sm font-medium">{s.label}</span>
                  <span className="block truncate text-xs text-muted-foreground">{s.hint}</span>
                </span>
                <span className="truncate text-sm font-medium lg:hidden">{s.label}</span>
              </Link>
            );
          })}
        </nav>

        {data.last_error && !busy && (
          <Alert variant="destructive">
            <AlertTitle>{STATUS[data.status]?.label ?? "Problem"}</AlertTitle>
            <AlertDescription className="whitespace-pre-wrap">{data.last_error}</AlertDescription>
          </Alert>
        )}

        <div>{children}</div>
      </div>
    </IntegrationContext.Provider>
  );
}
