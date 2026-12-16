"use client";

import Link from "next/link";
import { useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Loader2,
  MessageSquareWarning,
  RotateCcw,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import { toast } from "sonner";

import { ErrorAlert, KeyValue, MethodBadge, Mono } from "@/components/common";
import { BasisBadge, ToneBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Textarea } from "@/components/ui/textarea";
import { api, call, type PlanOut } from "@/lib/api";
import { dateTime } from "@/lib/format";
import type { IntegrationPlan } from "@/lib/plan";

const PLAN_STATUS = {
  pending_review: { label: "Waiting for your review", tone: "warning" },
  approved: { label: "Approved", tone: "success" },
  rejected: { label: "Rejected", tone: "danger" },
  superseded: { label: "Superseded", tone: "neutral" },
} as const;

export function PlanReview({
  integrationId,
  plan,
  onChanged,
  onReplan,
  replanDisabled,
}: {
  integrationId: string;
  plan: PlanOut;
  onChanged: () => Promise<void>;
  onReplan: (feedback: string | null) => void;
  replanDisabled: boolean;
}) {
  const body = plan.plan as unknown as IntegrationPlan;
  const pending = plan.status === "pending_review";
  const [accepted, setAccepted] = useState<string[]>(plan.accepted_assumptions);
  const [note, setNote] = useState("");
  const [rejecting, setRejecting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const allAccepted = body.assumptions.every((a) => accepted.includes(a.id));
  const path = { integration_id: integrationId, version: plan.version };

  async function approve() {
    setBusy(true);
    setError(null);
    try {
      await call(
        api.POST("/api/integrations/{integration_id}/plans/{version}/approve", {
          params: { path },
          body: { accepted_assumptions: accepted, note: note.trim() || null },
        }),
      );
      toast.success(`Plan version ${plan.version} approved`);
      await onChanged();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  async function reject() {
    if (note.trim().length < 3) {
      toast.error("Say what should change, so the next plan can address it.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await call(
        api.POST("/api/integrations/{integration_id}/plans/{version}/reject", {
          params: { path },
          body: { feedback: note.trim() },
        }),
      );
      toast.success("Plan rejected");
      setRejecting(false);
      await onChanged();
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  }

  const status = PLAN_STATUS[plan.status];

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-3">
              Integration plan · version {plan.version}
              <ToneBadge tone={status.tone}>{status.label}</ToneBadge>
            </CardTitle>
            <CardDescription>
              Written by {plan.ai_provider ?? "AI"} ({plan.ai_model ?? "unknown model"}) on{" "}
              {dateTime(plan.created_at)} from specification version {plan.spec_version}. Every
              endpoint, parameter and field was checked against the specification.
            </CardDescription>
          </div>
          {plan.status === "approved" && (
            <Button asChild>
              <Link href={`/integrations/${integrationId}/code`}>
                Generate code <ArrowRight />
              </Link>
            </Button>
          )}
        </div>
      </CardHeader>
      <CardContent className="space-y-6">
        <p className="text-sm">{body.summary}</p>

        <dl className="grid gap-4 rounded-lg border p-4 sm:grid-cols-3">
          <KeyValue label="Base URL">
            <Mono>{body.base_url}</Mono>
          </KeyValue>
          <KeyValue label="Authentication">
            <Mono>{body.auth_scheme}</Mono>{" "}
            <span className="text-muted-foreground">via {body.auth_config_keys.join(", ")}</span>
          </KeyValue>
          <KeyValue label="Configuration">
            {body.config_keys.map((k) => (
              <span key={k.name} className="mr-2 inline-flex items-center gap-1">
                <Mono>{k.name}</Mono>
                {k.secret && <span className="text-xs text-muted-foreground">secret</span>}
              </span>
            ))}
          </KeyValue>
        </dl>

        <div className="space-y-4">
          {body.categories.map((cat) => (
            <div key={cat.category} className="rounded-lg border">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/40 px-4 py-3">
                <div className="flex items-center gap-2">
                  <span className="font-semibold capitalize">{cat.category}</span>
                  {cat.supported ? (
                    <BasisBadge basis={cat.basis} assumptionId={cat.assumption_id} />
                  ) : (
                    <ToneBadge tone="danger">Not supported by the documented API</ToneBadge>
                  )}
                </div>
              </div>
              <div className="space-y-4 p-4">
                <p className="text-sm text-muted-foreground">{cat.interpretation}</p>
                {cat.steps.length > 0 && (
                  <ol className="space-y-3">
                    {cat.steps.map((s, i) => (
                      <li key={s.step_id} className="rounded-md border p-3">
                        <div className="flex flex-wrap items-center gap-2 text-sm">
                          <span className="text-xs text-muted-foreground">Step {i + 1}</span>
                          <MethodBadge method="GET" />
                          <Mono>{s.endpoint_id}</Mono>
                          {s.collect_all_pages && <ToneBadge tone="info" className="h-5 text-[11px]">all pages</ToneBadge>}
                        </div>
                        <p className="mt-1 text-sm text-muted-foreground">{s.purpose}</p>
                        {s.params.length > 0 && (
                          <ul className="mt-2 space-y-1">
                            {s.params.map((p) => (
                              <li key={p.name} className="flex flex-wrap items-center gap-2 text-xs">
                                <Mono>{p.name}</Mono>
                                <span className="text-muted-foreground">
                                  ←{" "}
                                  {p.source === "config"
                                    ? `config ${p.config_key}`
                                    : p.source === "previous_step"
                                      ? `${p.from_step}.${p.from_field}`
                                      : `"${p.value}"`}
                                </span>
                                <BasisBadge basis={p.basis} assumptionId={p.assumption_id} />
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    ))}
                  </ol>
                )}
                {cat.output_fields.length > 0 && (
                  <div>
                    <p className="mb-2 text-xs font-medium tracking-wide text-muted-foreground uppercase">
                      Output fields
                    </p>
                    <div className="overflow-hidden rounded-md border">
                      <table className="w-full text-sm">
                        <tbody className="divide-y">
                          {cat.output_fields.map((f) => (
                            <tr key={f.name}>
                              <td className="px-3 py-1.5">
                                <Mono>{f.name}</Mono>
                              </td>
                              <td className="px-3 py-1.5 font-mono text-xs text-muted-foreground">
                                {f.from_step}.{f.source_field}
                              </td>
                              <td className="hidden px-3 py-1.5 text-xs text-muted-foreground md:table-cell">
                                {f.description}
                              </td>
                              <td className="px-3 py-1.5 text-right">
                                <BasisBadge basis={f.basis} assumptionId={f.assumption_id} />
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}
                {cat.limitations.length > 0 && (
                  <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                    {cat.limitations.map((l) => (
                      <li key={l}>{l}</li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          ))}
        </div>

        {body.assumptions.length > 0 && (
          <div className="space-y-3 rounded-lg border border-amber-200 bg-amber-50/60 p-4 dark:border-amber-900 dark:bg-amber-950/30">
            <p className="flex items-center gap-2 text-sm font-semibold">
              <AlertTriangle className="size-4 text-amber-600" /> Assumptions ({body.assumptions.length})
              <span className="font-normal text-muted-foreground">
                Each must be accepted before code can be generated.
              </span>
            </p>
            {body.assumptions.map((a) => (
              <label key={a.id} className="flex items-start gap-3 rounded-md bg-background p-3 text-sm">
                <Checkbox
                  checked={accepted.includes(a.id)}
                  disabled={!pending}
                  onCheckedChange={(v) =>
                    setAccepted((prev) => (v === true ? [...prev, a.id] : prev.filter((x) => x !== a.id)))
                  }
                  className="mt-0.5"
                />
                <span className="space-y-1">
                  <span className="block font-medium">
                    {a.id}: {a.statement}
                  </span>
                  <span className="block text-muted-foreground">Why: {a.why_needed}</span>
                  <span className="block text-muted-foreground">Risk if wrong: {a.risk}</span>
                </span>
              </label>
            ))}
          </div>
        )}

        {(body.documentation_gaps.length > 0 || body.warnings.length > 0) && (
          <div className="grid gap-4 md:grid-cols-2">
            {body.documentation_gaps.length > 0 && (
              <div className="rounded-lg border p-4">
                <p className="mb-2 text-sm font-semibold">Documentation gaps</p>
                <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                  {body.documentation_gaps.map((g) => (
                    <li key={g}>{g}</li>
                  ))}
                </ul>
              </div>
            )}
            {body.warnings.length > 0 && (
              <div className="rounded-lg border p-4">
                <p className="mb-2 text-sm font-semibold">Warnings</p>
                <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                  {body.warnings.map((w) => (
                    <li key={w}>{w}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        )}

        <ErrorAlert error={error} />

        {pending ? (
          <div className="space-y-3 border-t pt-4">
            <Textarea
              placeholder={rejecting ? "What should the next plan do differently?" : "Optional review note"}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              maxLength={2000}
            />
            <div className="flex flex-wrap gap-2">
              {rejecting ? (
                <>
                  <Button variant="destructive" onClick={reject} disabled={busy}>
                    {busy ? <Loader2 className="animate-spin" /> : <ThumbsDown />} Reject with feedback
                  </Button>
                  <Button variant="ghost" onClick={() => setRejecting(false)} disabled={busy}>
                    Cancel
                  </Button>
                </>
              ) : (
                <>
                  <Button onClick={approve} disabled={busy || !allAccepted}>
                    {busy ? <Loader2 className="animate-spin" /> : <ThumbsUp />} Approve plan
                  </Button>
                  <Button variant="outline" onClick={() => setRejecting(true)} disabled={busy}>
                    <ThumbsDown /> Reject
                  </Button>
                  {!allAccepted && (
                    <span className="self-center text-xs text-muted-foreground">
                      Accept every assumption to approve, or reject the plan.
                    </span>
                  )}
                </>
              )}
            </div>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-3 border-t pt-4 text-sm text-muted-foreground">
            {plan.status === "approved" ? (
              <CheckCircle2 className="size-4 text-emerald-600" />
            ) : (
              <MessageSquareWarning className="size-4" />
            )}
            <span>
              {plan.reviewed_by
                ? `${plan.status === "approved" ? "Approved" : "Reviewed"} by ${plan.reviewed_by} on ${dateTime(plan.reviewed_at)}`
                : status.label}
              {plan.review_note ? ` — “${plan.review_note}”` : ""}
            </span>
            {plan.status === "rejected" && (
              <Button size="sm" variant="outline" onClick={() => onReplan(plan.review_note)} disabled={replanDisabled}>
                <RotateCcw /> Plan again with this feedback
              </Button>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
