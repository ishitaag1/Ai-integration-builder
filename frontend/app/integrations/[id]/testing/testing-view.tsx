"use client";

import Link from "next/link";
import { useState } from "react";
import {
  ArrowRight,
  Box,
  CheckCircle2,
  ChevronDown,
  FileSearch,
  Loader2,
  Network,
  Play,
  RefreshCw,
  Repeat,
  ShieldAlert,
  Wand2,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";

import { EmptyState, ErrorAlert, Mono, SectionTitle } from "@/components/common";
import { DEFAULT_PROVIDER, ProviderSelect, providerParam } from "@/components/provider-select";
import { PassBadge, ToneBadge } from "@/components/status-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Skeleton } from "@/components/ui/skeleton";
import { api, call, callOrNull, type Job, type ValidationReport } from "@/lib/api";
import { dateTime, duration } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

import { useIntegration } from "../integration-context";
import { CorrectionHistory } from "./correction-history";

const CHECK_LABEL: Record<string, string> = {
  syntax: "Python syntax",
  policy: "Product policy (imports, network, read-only, no eval/exec)",
  secrets: "Secret scan",
  integrity: "Template integrity",
  ruff_lint: "Ruff lint and security rules",
  ruff_format: "Ruff formatting",
};

const JOB_LABEL: Record<string, string> = {
  unit_tests: "Generated unit tests",
  "errors:rate_limit": "Rate limit (HTTP 429)",
  "errors:unauthorized": "Wrong credentials (HTTP 401)",
  "errors:server_error": "Server error (HTTP 500)",
};

type Check = { name: string; passed: boolean; message: string };

function checks(job: Job): Check[] {
  return job.checks as unknown as Check[];
}

export function TestingView() {
  const { id, integration, refresh } = useIntegration();
  const s = integration.status;
  const validating = s === "validating";
  const testing = s === "testing";
  const correcting = s === "correcting";

  const validation = useApi(
    `validation:${id}:${integration.updated_at}`,
    () =>
      callOrNull(
        api.GET("/api/integrations/{integration_id}/validation", {
          params: { path: { integration_id: id } },
        }),
      ),
    { refreshInterval: validating ? 1500 : 0 },
  );
  const results = useApi(
    `test-results:${id}:${integration.updated_at}`,
    () =>
      callOrNull(
        api.GET("/api/integrations/{integration_id}/test-results", {
          params: { path: { integration_id: id } },
        }),
      ),
    { refreshInterval: testing ? 1500 : 0 },
  );
  const sandbox = useApi("sandbox-status", () => call(api.GET("/api/sandbox/status")), {
    refreshInterval: 15_000,
  });
  const corrections = useApi(`corrections:${id}:${integration.updated_at}`, () =>
    callOrNull(
      api.GET("/api/integrations/{integration_id}/corrections", {
        params: { path: { integration_id: id } },
      }),
    ),
  );

  const [provider, setProvider] = useState(DEFAULT_PROVIDER);
  const [action, setAction] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  async function run(kind: "validate" | "test" | "fix") {
    setAction(kind);
    setError(null);
    try {
      const path = { path: { integration_id: id } };
      if (kind === "validate") {
        await call(api.POST("/api/integrations/{integration_id}/validate", { params: path }));
      } else if (kind === "test") {
        await call(api.POST("/api/integrations/{integration_id}/test", { params: path }));
      } else {
        await call(
          api.POST("/api/integrations/{integration_id}/fix", {
            params: path,
            body: { provider: providerParam(provider) },
          }),
        );
      }
      await refresh();
      toast.success(
        kind === "validate" ? "Static validation started" : kind === "test" ? "Sandbox tests started" : "AI correction started",
      );
    } catch (e) {
      setError(e);
    } finally {
      setAction(null);
    }
  }

  if (validation.isLoading) return <Skeleton className="h-96" />;
  if (!validation.data && !["generating", "validating"].includes(s)) {
    return (
      <EmptyState
        icon={FileSearch}
        title="No generated code to check yet"
        description="Static validation runs automatically after code generation."
        action={
          <Button asChild size="sm" variant="outline">
            <Link href={`/integrations/${id}/code`}>Go to code generation</Link>
          </Button>
        }
      />
    );
  }

  const v = validation.data;
  const t = results.data;
  const versionsMatch = !!v && !!t && v.artifact_version === t.artifact_version;
  const jobs = versionsMatch ? t!.jobs : [];
  const connectivity = jobs.filter((j) => j.kind === "connectivity");
  const errorJobs = jobs.filter((j) => j.kind === "error_handling");
  const unit = jobs.find((j) => j.kind === "unit_tests");
  const paginationChecks = connectivity.flatMap((j) => checks(j).filter((c) => c.name.startsWith("pagination:")));
  const canTest = s === "validated" || ((s === "test_failed" || s === "ready_for_approval") && !!v?.passed);
  const canFix = s === "validation_failed" || s === "test_failed";
  const busy = validating || testing || correcting || action !== null;
  const failedChecks = jobs.flatMap((j) => checks(j).filter((c) => !c.passed).map((c) => ({ job: j.job, ...c })));

  return (
    <div className="space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <Tile
          icon={FileSearch}
          label="Static validation"
          passed={validating ? undefined : v?.passed}
          detail={v ? `${v.errors} errors · ${v.warnings} warnings` : "Not run"}
          running={validating}
        />
        <Tile
          icon={Box}
          label="Sandbox execution"
          passed={testing ? undefined : unit?.passed}
          detail={unit ? `${(unit.details as { counts?: Record<string, number> }).counts?.passed ?? 0} unit tests passed` : "Not run"}
          running={testing}
        />
        <Tile
          icon={Network}
          label="API connectivity"
          passed={testing ? undefined : connectivity.length ? connectivity.every((j) => j.passed) : null}
          detail={connectivity.length ? `${connectivity.filter((j) => j.passed).length}/${connectivity.length} categories` : "Not run"}
          running={testing}
        />
        <Tile
          icon={Repeat}
          label="Pagination"
          passed={testing ? undefined : paginationChecks.length ? paginationChecks.every((c) => c.passed) : null}
          detail={paginationChecks.length ? `${paginationChecks.filter((c) => c.passed).length}/${paginationChecks.length} paginated calls` : "Not run"}
          running={testing}
        />
        <Tile
          icon={ShieldAlert}
          label="Error handling"
          passed={testing ? undefined : errorJobs.length ? errorJobs.every((j) => j.passed) : null}
          detail={errorJobs.length ? `${errorJobs.filter((j) => j.passed).length}/${errorJobs.length} scenarios` : "Not run"}
          running={testing}
        />
      </div>

      <ErrorAlert error={error} />

      {canFix && (
        <Alert className="border-amber-300 bg-amber-50/70 dark:border-amber-900 dark:bg-amber-950/30">
          <Wand2 />
          <AlertTitle>Checks failed. AI can attempt a controlled correction.</AlertTitle>
          <AlertDescription className="space-y-3">
            <p>
              Only the AI-written module and tests named in the failures can change. The fix must
              follow the approved plan, keep every test, and becomes a new code version with a diff.
              Validation and sandbox tests then run again. At most 3 corrections per generation.
            </p>
            <div className="flex flex-wrap items-start gap-3">
              <ProviderSelect value={provider} onChange={setProvider} />
              <Button onClick={() => run("fix")} disabled={busy}>
                {action === "fix" ? <Loader2 className="animate-spin" /> : <Wand2 />} Correct with AI
              </Button>
            </div>
          </AlertDescription>
        </Alert>
      )}

      {correcting && (
        <Alert>
          <Loader2 className="animate-spin" />
          <AlertTitle>AI correction running</AlertTitle>
          <AlertDescription>Validation and sandbox tests run again automatically afterwards.</AlertDescription>
        </Alert>
      )}

      <ValidationSection
        report={v}
        running={validating}
        onRun={() => run("validate")}
        disabled={busy || !v}
      />

      <section className="space-y-3">
        <SectionTitle
          description="Runs the generated code in Docker against a mock API built from the documentation: read-only file system, no capabilities, non-root, resource limits, and no internet. Credentials are random fake values."
          actions={
            <Button onClick={() => run("test")} disabled={busy || !canTest || sandbox.data?.available === false}>
              {testing || action === "test" ? <Loader2 className="animate-spin" /> : <Play />}
              {t ? "Run sandbox tests again" : "Run sandbox tests"}
            </Button>
          }
        >
          Sandbox tests
        </SectionTitle>

        {sandbox.data && !sandbox.data.available && (
          <Alert variant="destructive">
            <Box />
            <AlertTitle>Docker is not available</AlertTitle>
            <AlertDescription>
              <p>
                {(sandbox.data.message ?? "Docker did not respond.").split(" (")[0]} Generated code
                is never run outside the sandbox.
              </p>
              {sandbox.data.message?.includes(" (") && (
                <p className="font-mono text-xs break-all opacity-80">
                  {sandbox.data.message.slice(sandbox.data.message.indexOf(" (") + 1)}
                </p>
              )}
            </AlertDescription>
          </Alert>
        )}

        {testing && (
          <Card>
            <CardContent className="flex items-center gap-3 text-sm">
              <Loader2 className="size-4 animate-spin text-primary" />
              {t?.progress ?? "Starting the sandbox…"}
            </CardContent>
          </Card>
        )}

        {t && !testing && t.run_status === "failed" && t.run_error && (
          <ErrorAlert error={t.run_error} title="The sandbox run could not complete" />
        )}

        {t && !versionsMatch && !testing && (
          <p className="text-sm text-muted-foreground">
            The latest sandbox run tested code version {t.artifact_version}; the current code is
            version {v?.artifact_version}. Run the tests again.
          </p>
        )}

        {jobs.length > 0 && (
          <div className="space-y-2">
            <p className="text-xs text-muted-foreground">
              Code version {t!.artifact_version} · {t!.mode} API · {t!.docker_version ? `Docker ${t!.docker_version}` : ""} · finished {dateTime(t!.finished_at)}
            </p>
            {jobs.map((job) => (
              <JobRow key={job.job} job={job} />
            ))}
          </div>
        )}

        {!t && !testing && (
          <EmptyState
            icon={Box}
            title="Not tested in the sandbox yet"
            description={
              v?.passed
                ? "Static validation passed. Run the sandbox tests to check behaviour."
                : "Sandbox tests run only after static validation passes."
            }
          />
        )}
      </section>

      {failedChecks.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Error report</CardTitle>
            <CardDescription>Every failed check from the latest sandbox run.</CardDescription>
          </CardHeader>
          <CardContent>
            <ul className="space-y-2 text-sm">
              {failedChecks.map((c) => (
                <li key={`${c.job}:${c.name}`} className="flex gap-2">
                  <XCircle className="mt-0.5 size-4 shrink-0 text-red-600" />
                  <span>
                    <Mono>{c.job}</Mono> <Mono>{c.name}</Mono> {c.message}
                  </span>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {corrections.data && corrections.data.length > 0 && <CorrectionHistory corrections={corrections.data} />}

      {s === "ready_for_approval" && (
        <div className="flex justify-end">
          <Button asChild>
            <Link href={`/integrations/${id}/deploy`}>
              Review deployment <ArrowRight />
            </Link>
          </Button>
        </div>
      )}
    </div>
  );
}

function Tile({
  icon: Icon,
  label,
  passed,
  detail,
  running,
}: {
  icon: React.ComponentType<{ className?: string }>;
  label: string;
  passed: boolean | null | undefined;
  detail: string;
  running?: boolean;
}) {
  return (
    <Card className="py-4">
      <CardContent className="space-y-2 px-4">
        <div className="flex items-center justify-between">
          <Icon className="size-4 text-muted-foreground" />
          {running ? (
            <ToneBadge tone="busy" spinning>
              Running
            </ToneBadge>
          ) : (
            <PassBadge passed={passed} />
          )}
        </div>
        <p className="text-sm font-medium">{label}</p>
        <p className="text-xs text-muted-foreground">{detail}</p>
      </CardContent>
    </Card>
  );
}

function ValidationSection({
  report,
  running,
  onRun,
  disabled,
}: {
  report: ValidationReport | null | undefined;
  running: boolean;
  onRun: () => void;
  disabled: boolean;
}) {
  return (
    <section className="space-y-3">
      <SectionTitle
        description={
          report
            ? `Code version ${report.artifact_version} · ${report.ruff_version ?? "ruff"} · ${dateTime(report.finished_at ?? report.started_at)}. Static only: the code is not run.`
            : "Static checks of the generated code."
        }
        actions={
          <Button variant="outline" onClick={onRun} disabled={disabled}>
            {running ? <Loader2 className="animate-spin" /> : <RefreshCw />} Validate again
          </Button>
        }
      >
        Static validation
      </SectionTitle>
      {report?.run_error && <ErrorAlert error={report.run_error} title="Validation could not run" />}
      <Card className="gap-0 py-0">
        <ul className="divide-y">
          {(report?.checks ?? []).map((c) => (
            <li key={c.tool}>
              <Collapsible>
                <CollapsibleTrigger className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-muted/40" disabled={c.findings.length === 0 && !c.error}>
                  {c.passed ? (
                    <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
                  ) : (
                    <XCircle className="size-4 shrink-0 text-red-600" />
                  )}
                  <span className="min-w-0 flex-1">
                    <span className="block text-sm font-medium">{CHECK_LABEL[c.tool] ?? c.tool}</span>
                    {c.description && <span className="block truncate text-xs text-muted-foreground">{c.description}</span>}
                  </span>
                  <span className="text-xs text-muted-foreground tabular-nums">
                    {c.errors} errors · {c.warnings} warnings
                  </span>
                  {(c.findings.length > 0 || c.error) && <ChevronDown className="size-4 text-muted-foreground" />}
                </CollapsibleTrigger>
                <CollapsibleContent className="border-t bg-muted/20 px-4 py-3">
                  {c.error && <p className="mb-2 text-sm text-red-600">{c.error}</p>}
                  <ul className="space-y-1.5 text-sm">
                    {(c.findings as { rule: string; severity: string; message: string; file?: string | null; line?: number | null }[]).map((f, i) => (
                      <li key={i} className="flex flex-wrap items-baseline gap-2">
                        <ToneBadge tone={f.severity === "error" ? "danger" : f.severity === "warning" ? "warning" : "neutral"} className="h-5 text-[11px]">
                          {f.rule}
                        </ToneBadge>
                        {f.file && (
                          <Mono>
                            {f.file}
                            {f.line ? `:${f.line}` : ""}
                          </Mono>
                        )}
                        <span className="min-w-0 flex-1">{f.message}</span>
                      </li>
                    ))}
                  </ul>
                  {c.findings_total > c.findings.length && (
                    <p className="mt-2 text-xs text-muted-foreground">
                      Showing {c.findings.length} of {c.findings_total} findings.
                    </p>
                  )}
                </CollapsibleContent>
              </Collapsible>
            </li>
          ))}
          {!report && (
            <li className="flex items-center gap-2 px-4 py-6 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" /> Waiting for the first validation…
            </li>
          )}
        </ul>
      </Card>
    </section>
  );
}

function JobRow({ job }: { job: Job }) {
  const list = checks(job);
  const failed = list.filter((c) => !c.passed).length;
  const label =
    JOB_LABEL[job.job] ??
    (job.kind === "connectivity" ? `Connectivity · ${job.category}` : job.job);
  return (
    <Collapsible defaultOpen={!job.passed}>
      <Card className="gap-0 py-0">
        <CollapsibleTrigger className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-muted/40">
          {job.passed ? (
            <CheckCircle2 className="size-4 shrink-0 text-emerald-600" />
          ) : (
            <XCircle className="size-4 shrink-0 text-red-600" />
          )}
          <span className="min-w-0 flex-1">
            <span className="block text-sm font-medium">{label}</span>
            <span className="block text-xs text-muted-foreground">
              {list.length} checks{failed ? ` · ${failed} failed` : ""} · {job.requests} API requests · exit{" "}
              {job.exit_code ?? "—"} · {duration(job.duration_ms)}
              {job.timed_out ? " · timed out" : ""}
            </span>
          </span>
          <ChevronDown className="size-4 text-muted-foreground" />
        </CollapsibleTrigger>
        <CollapsibleContent className="space-y-3 border-t px-4 py-3">
          <ul className="grid gap-1.5 md:grid-cols-2">
            {list.map((c) => (
              <li key={c.name} className="flex gap-2 text-sm">
                {c.passed ? (
                  <CheckCircle2 className="mt-0.5 size-3.5 shrink-0 text-emerald-600" />
                ) : (
                  <XCircle className="mt-0.5 size-3.5 shrink-0 text-red-600" />
                )}
                <span className={cn("min-w-0", !c.passed && "text-red-700 dark:text-red-400")}>
                  <span className="font-mono text-[12px]">{c.name}</span>{" "}
                  <span className="text-muted-foreground">{c.message}</span>
                </span>
              </li>
            ))}
          </ul>
          {job.logs && (
            <details className="rounded-md border bg-muted/30">
              <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-muted-foreground">
                Logs (credentials redacted)
              </summary>
              <pre className="max-h-80 overflow-auto border-t px-3 py-2 font-mono text-[12px] leading-relaxed whitespace-pre-wrap">
                {job.logs}
              </pre>
            </details>
          )}
        </CollapsibleContent>
      </Card>
    </Collapsible>
  );
}
