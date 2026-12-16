"use client";

import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  CircleDashed,
  History,
  Loader2,
  Rocket,
  RotateCcw,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";

import { ErrorAlert, KeyValue, Mono } from "@/components/common";
import { ToneBadge } from "@/components/status-badge";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { api, call, type Deployment } from "@/lib/api";
import { dateTime } from "@/lib/format";
import { useActor, useApi } from "@/lib/hooks";

import { useIntegration } from "../integration-context";
import { PermissionSummary, type Permissions } from "./permission-summary";

const DEP_STATUS = {
  pending_approval: { label: "Waiting for approval", tone: "warning" },
  approved: { label: "Approved", tone: "info" },
  rejected: { label: "Rejected", tone: "neutral" },
  deployed: { label: "Live", tone: "success" },
  superseded: { label: "Superseded", tone: "neutral" },
  rolled_back: { label: "Rolled back", tone: "danger" },
} as const;

type ReadinessCheck = { name: string; passed: boolean; message: string; blocking: boolean };

export function DeployView() {
  const { id, integration, refresh } = useIntegration();
  const actor = useActor();
  const readiness = useApi(`readiness:${id}:${integration.updated_at}`, () =>
    call(
      api.GET("/api/integrations/{integration_id}/deployment/readiness", {
        params: { path: { integration_id: id } },
      }),
    ),
  );
  const deployments = useApi(`deployments:${id}`, () =>
    call(
      api.GET("/api/integrations/{integration_id}/deployments", {
        params: { path: { integration_id: id } },
      }),
    ),
  );

  const [notes, setNotes] = useState("");
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [dialog, setDialog] = useState<
    { kind: "reject"; dep: Deployment } | { kind: "rollback"; target: Deployment | null } | null
  >(null);
  const [reason, setReason] = useState("");

  async function act(name: string, fn: () => Promise<unknown>, success: string) {
    setBusy(name);
    setError(null);
    try {
      await fn();
      toast.success(success);
      setDialog(null);
      setReason("");
      setNotes("");
      setAck(false);
      await Promise.all([deployments.mutate(), readiness.mutate(), refresh()]);
    } catch (e) {
      setError(e);
    } finally {
      setBusy(null);
    }
  }

  if (!readiness.data || !deployments.data) {
    return readiness.error || deployments.error ? (
      <ErrorAlert error={readiness.error ?? deployments.error} />
    ) : (
      <Skeleton className="h-96" />
    );
  }

  const r = readiness.data;
  const list = deployments.data;
  const pending = list.find((d) => d.status === "pending_approval");
  const active = list.find((d) => d.active);
  const checks = r.checks as unknown as ReadinessCheck[];
  const blocking = checks.filter((c) => c.blocking);
  const warnings = checks.filter((c) => !c.blocking && !c.passed);
  const isRequester = pending?.requested_by === actor;
  const canRollback = !!active && list.some((d) => d.status === "superseded");
  // The exact code (generation run + version) that readiness was computed for is already live.
  const alreadyLive =
    !!active &&
    active.generation_run_id === r.generation_run_id &&
    active.artifact_version === r.artifact_version;
  const path = { integration_id: id };

  return (
    <div className="space-y-6">
      {active && (
        <Card className="border-emerald-200 bg-emerald-50/50 dark:border-emerald-900 dark:bg-emerald-950/20">
          <CardContent className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex items-center gap-3">
              <span className="flex size-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300">
                <Rocket className="size-5" />
              </span>
              <div>
                <p className="font-semibold">Code version {active.artifact_version} is live</p>
                <p className="text-sm text-muted-foreground">
                  Approved by {active.approved_by} · published {dateTime(active.deployed_at)}
                  {active.restored_from_id ? " · restored by rollback" : ""}
                </p>
              </div>
            </div>
            <Button
              variant="outline"
              onClick={() => setDialog({ kind: "rollback", target: null })}
              disabled={!canRollback || busy !== null}
              title={canRollback ? undefined : "No earlier release to roll back to"}
            >
              <RotateCcw /> Roll back
            </Button>
          </CardContent>
        </Card>
      )}

      <ErrorAlert error={error} title="That did not work" />

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              Integration readiness
              <ToneBadge tone={r.ready ? "success" : "danger"}>{r.ready ? "Ready" : "Not ready"}</ToneBadge>
            </CardTitle>
            <CardDescription>
              Worked out from stored results for code version {r.artifact_version ?? "—"}, never
              assumed. Every blocking check must pass.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <ul className="space-y-2.5">
              {blocking.map((c) => (
                <li key={c.name} className="flex gap-2.5 text-sm">
                  {c.passed ? (
                    <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-emerald-600" />
                  ) : (
                    <XCircle className="mt-0.5 size-4 shrink-0 text-red-600" />
                  )}
                  <span>{c.message}</span>
                </li>
              ))}
            </ul>
            {warnings.length > 0 && (
              <div className="space-y-2 rounded-lg border border-amber-200 bg-amber-50/60 p-3 dark:border-amber-900 dark:bg-amber-950/30">
                {warnings.map((c) => (
                  <p key={c.name} className="flex gap-2.5 text-sm">
                    <AlertTriangle className="mt-0.5 size-4 shrink-0 text-amber-600" />
                    <span>{c.message}</span>
                  </p>
                ))}
              </div>
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4" /> Customer approval
            </CardTitle>
            <CardDescription>
              One person requests, a different person approves. Generated code is never run on
              the production server; approval publishes an immutable release bundle.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            {pending ? (
              <div className="space-y-3">
                <div className="rounded-lg border p-3 text-sm">
                  <p className="font-medium">Request for code version {pending.artifact_version}</p>
                  <p className="text-muted-foreground">
                    by {pending.requested_by} · {dateTime(pending.created_at)}
                  </p>
                  {pending.notes && <p className="mt-1">“{pending.notes}”</p>}
                </div>
                {isRequester ? (
                  <Alert>
                    <AlertTriangle />
                    <AlertTitle>You requested this deployment</AlertTitle>
                    <AlertDescription>
                      Someone else must approve it. In this demo, switch the identity at the top
                      right to Bob.
                    </AlertDescription>
                  </Alert>
                ) : (
                  <label className="flex items-start gap-2 text-sm">
                    <Checkbox checked={ack} onCheckedChange={(v) => setAck(v === true)} className="mt-0.5" />
                    <span>I reviewed the permission summary and the readiness checks.</span>
                  </label>
                )}
                <Textarea placeholder="Approval note (optional)" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} disabled={isRequester} />
                <div className="flex flex-wrap gap-2">
                  <Button
                    disabled={isRequester || !ack || busy !== null}
                    onClick={() =>
                      act(
                        "approve",
                        () =>
                          call(
                            api.POST("/api/integrations/{integration_id}/deployments/{deployment_id}/approve", {
                              params: { path: { ...path, deployment_id: pending.id } },
                              body: { acknowledged_permissions: ack, notes: notes.trim() || null },
                            }),
                          ),
                        "Approved and published",
                      )
                    }
                  >
                    {busy === "approve" ? <Loader2 className="animate-spin" /> : <ThumbsUp />} Approve and deploy
                  </Button>
                  <Button variant="outline" disabled={busy !== null} onClick={() => setDialog({ kind: "reject", dep: pending })}>
                    <ThumbsDown /> Reject
                  </Button>
                </div>
              </div>
            ) : alreadyLive ? (
              <p className="flex items-center gap-2 text-sm text-muted-foreground">
                <CheckCircle2 className="size-4 text-emerald-600" /> This code version is live.
                Generate or correct code to prepare the next release.
              </p>
            ) : (
              <div className="space-y-3">
                {!r.ready && (
                  <p className="flex items-center gap-2 text-sm text-muted-foreground">
                    <CircleDashed className="size-4" /> Resolve the failing readiness checks first.
                  </p>
                )}
                <Textarea placeholder="What changes in this release? (optional)" value={notes} onChange={(e) => setNotes(e.target.value)} maxLength={2000} disabled={!r.ready} />
                <Button
                  disabled={!r.ready || busy !== null}
                  onClick={() =>
                    act(
                      "request",
                      () =>
                        call(
                          api.POST("/api/integrations/{integration_id}/deployments", {
                            params: { path },
                            body: { notes: notes.trim() || null },
                          }),
                        ),
                      "Deployment requested. Waiting for approval.",
                    )
                  }
                >
                  {busy === "request" ? <Loader2 className="animate-spin" /> : <Rocket />} Request deployment
                </Button>
                <p className="text-xs text-muted-foreground">Requesting as {actor}.</p>
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {r.permissions && <PermissionSummary permissions={r.permissions as unknown as Permissions} />}

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            <History className="size-4" /> Deployment history
          </CardTitle>
          <CardDescription>Requests, approvals, releases and rollbacks. Also recorded in the audit log.</CardDescription>
        </CardHeader>
        <CardContent>
          {list.length === 0 ? (
            <p className="text-sm text-muted-foreground">No deployments yet.</p>
          ) : (
            <ul className="divide-y rounded-lg border">
              {list.map((d) => {
                const st = DEP_STATUS[d.status];
                const restorable = !d.active && d.deployed_at && !!active;
                return (
                  <li key={d.id} className="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
                    <ToneBadge tone={st.tone}>{st.label}</ToneBadge>
                    <span className="font-medium">Code version {d.artifact_version}</span>
                    <span className="min-w-0 flex-1 text-muted-foreground">
                      requested by {d.requested_by}
                      {d.approved_by ? ` · approved by ${d.approved_by}` : ""}
                      {d.deployed_at ? ` · published ${dateTime(d.deployed_at)}` : ` · ${dateTime(d.created_at)}`}
                      {d.notes ? ` · ${d.notes.split("\n").at(-1)}` : ""}
                    </span>
                    {restorable && (
                      <Button size="sm" variant="ghost" disabled={busy !== null} onClick={() => setDialog({ kind: "rollback", target: d })}>
                        <RotateCcw /> Restore
                      </Button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
          {active?.release_path && (
            <dl className="mt-4">
              <KeyValue label="Live release folder">
                <Mono>{active.release_path}</Mono>
              </KeyValue>
            </dl>
          )}
        </CardContent>
      </Card>

      <Dialog open={!!dialog} onOpenChange={(open) => !open && setDialog(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {dialog?.kind === "reject"
                ? "Reject this deployment request"
                : dialog?.kind === "rollback" && dialog.target
                  ? `Restore code version ${dialog.target.artifact_version}`
                  : "Roll back to the previous release"}
            </DialogTitle>
            <DialogDescription>
              {dialog?.kind === "reject"
                ? "Nothing is published. The reason is recorded."
                : "The earlier release's file hashes are checked again before it is republished. The reason is recorded in the audit log."}
            </DialogDescription>
          </DialogHeader>
          <Textarea autoFocus placeholder="Reason (required)" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} />
          <DialogFooter>
            <Button variant="ghost" onClick={() => setDialog(null)}>
              Cancel
            </Button>
            <Button
              variant={dialog?.kind === "reject" ? "destructive" : "default"}
              disabled={reason.trim().length < 3 || busy !== null}
              onClick={() => {
                if (!dialog) return;
                if (dialog.kind === "reject") {
                  act(
                    "reject",
                    () =>
                      call(
                        api.POST("/api/integrations/{integration_id}/deployments/{deployment_id}/reject", {
                          params: { path: { ...path, deployment_id: dialog.dep.id } },
                          body: { reason: reason.trim() },
                        }),
                      ),
                    "Deployment request rejected",
                  );
                } else {
                  act(
                    "rollback",
                    () =>
                      call(
                        api.POST("/api/integrations/{integration_id}/deployments/rollback", {
                          params: { path },
                          body: { reason: reason.trim(), target_deployment_id: dialog.target?.id ?? null },
                        }),
                      ),
                    "Rolled back",
                  );
                }
              }}
            >
              {busy ? <Loader2 className="animate-spin" /> : dialog?.kind === "reject" ? <ThumbsDown /> : <RotateCcw />}
              {dialog?.kind === "reject" ? "Reject" : "Roll back"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
