import { CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";

import type { Schemas } from "@/lib/api";
import { duration } from "@/lib/format";

type Stage = Schemas["StageRunOut"];

const LABELS: Record<string, string> = {
  doc_extraction: "Stage 1 · Documentation extraction",
  api_understanding: "Stage 2 · API understanding",
  planning: "Stage 3 · Integration planning",
  code_generation: "Stage 4 · Code generation",
  static_validation: "Stage 5 · Static validation",
  sandbox_testing: "Stage 6 · Sandbox testing",
  error_correction: "Stage 7 · Error correction",
};

/** Stages of one pipeline run, with status, timing and any error. */
export function StageTimeline({
  stages,
  expected = [],
}: {
  stages: Stage[];
  expected?: string[];
}) {
  const seen = new Set(stages.map((s) => s.stage));
  const pending = expected.filter((e) => !seen.has(e as Stage["stage"]));
  return (
    <ol className="space-y-3">
      {stages.map((s) => {
        const progress =
          s.status === "running" && s.output_json && typeof s.output_json === "object"
            ? (s.output_json as { progress?: string }).progress
            : undefined;
        return (
          <li key={s.id} className="flex gap-3">
            {s.status === "succeeded" ? (
              <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-emerald-600" />
            ) : s.status === "running" ? (
              <Loader2 className="mt-0.5 size-4 shrink-0 animate-spin text-primary" />
            ) : s.status === "failed" ? (
              <XCircle className="mt-0.5 size-4 shrink-0 text-red-600" />
            ) : (
              <Circle className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
            )}
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <p className="text-sm font-medium">{LABELS[s.stage] ?? s.stage}</p>
                <p className="text-xs text-muted-foreground tabular-nums">
                  {s.status === "running" ? "running…" : duration(s.latency_ms)}
                </p>
              </div>
              {progress && <p className="text-xs text-muted-foreground">{progress}</p>}
              {s.error && <p className="mt-1 text-xs whitespace-pre-wrap text-red-600">{s.error}</p>}
            </div>
          </li>
        );
      })}
      {pending.map((p) => (
        <li key={p} className="flex gap-3 text-muted-foreground">
          <Circle className="mt-0.5 size-4 shrink-0" />
          <p className="text-sm">{LABELS[p] ?? p}</p>
        </li>
      ))}
    </ol>
  );
}
