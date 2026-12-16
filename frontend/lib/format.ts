import type { IntegrationStatus } from "./api";

export type Tone = "neutral" | "info" | "busy" | "success" | "warning" | "danger";

export const STATUS: Record<IntegrationStatus, { label: string; tone: Tone }> = {
  draft: { label: "Draft", tone: "neutral" },
  analyzing: { label: "Analyzing docs", tone: "busy" },
  analyzed: { label: "Analyzed", tone: "info" },
  configured: { label: "Configured", tone: "info" },
  planning: { label: "Planning", tone: "busy" },
  plan_review: { label: "Plan needs review", tone: "warning" },
  plan_approved: { label: "Plan approved", tone: "info" },
  generating: { label: "Generating code", tone: "busy" },
  generated: { label: "Code generated", tone: "info" },
  validating: { label: "Validating", tone: "busy" },
  validated: { label: "Validated", tone: "info" },
  validation_failed: { label: "Validation failed", tone: "danger" },
  testing: { label: "Testing in sandbox", tone: "busy" },
  test_failed: { label: "Tests failed", tone: "danger" },
  correcting: { label: "Correcting", tone: "busy" },
  ready_for_approval: { label: "Ready for approval", tone: "warning" },
  deployed: { label: "Deployed", tone: "success" },
  failed: { label: "Failed", tone: "danger" },
};

export const BUSY: IntegrationStatus[] = [
  "analyzing",
  "planning",
  "generating",
  "validating",
  "testing",
  "correcting",
];

export const TONE_CLASS: Record<Tone, string> = {
  neutral: "bg-muted text-muted-foreground border-border",
  info: "bg-sky-50 text-sky-700 border-sky-200 dark:bg-sky-950 dark:text-sky-300 dark:border-sky-900",
  busy: "bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-indigo-950 dark:text-indigo-300 dark:border-indigo-900",
  success:
    "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300 dark:border-emerald-900",
  warning:
    "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300 dark:border-amber-900",
  danger: "bg-red-50 text-red-700 border-red-200 dark:bg-red-950 dark:text-red-300 dark:border-red-900",
};

export const METHOD_CLASS: Record<string, string> = {
  GET: "bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950 dark:text-emerald-300",
  POST: "bg-sky-50 text-sky-700 border-sky-200 dark:bg-sky-950 dark:text-sky-300",
  PUT: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300",
  PATCH: "bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950 dark:text-amber-300",
  DELETE: "bg-red-50 text-red-700 border-red-200 dark:bg-red-950 dark:text-red-300",
};

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "—";
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return `${days} d ago`;
}

export function dateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

export function duration(ms: number | null | undefined): string {
  if (ms == null) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.floor(ms / 60_000)} min ${Math.round((ms % 60_000) / 1000)} s`;
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** "audit action" → readable sentence fragment. */
export function actionLabel(action: string): string {
  const map: Record<string, string> = {
    "integration.created": "created the integration",
    "analysis.started": "started documentation analysis",
    "analysis.completed": "finished documentation analysis",
    "analysis.failed": "documentation analysis failed",
    "config.saved": "saved the configuration",
    "ai.connectivity_test": "tested the AI provider connection",
    "planning.started": "asked AI for an integration plan",
    "planning.completed": "received an integration plan",
    "planning.failed": "planning failed",
    "plan.approved": "approved the plan",
    "plan.rejected": "rejected the plan",
    "generation.started": "started code generation",
    "generation.completed": "generated the code",
    "generation.failed": "code generation failed",
    "validation.started": "started static validation",
    "validation.completed": "finished static validation",
    "validation.failed": "static validation could not run",
    "testing.started": "started sandbox tests",
    "testing.completed": "finished sandbox tests",
    "testing.failed": "sandbox tests could not run",
    "correction.started": "asked AI to correct failures",
    "correction.completed": "applied an AI correction",
    "correction.failed": "AI correction failed",
    "deployment.requested": "requested deployment",
    "deployment.approved": "approved deployment",
    "deployment.rejected": "rejected deployment",
    "deployment.deployed": "published a release",
    "deployment.rolled_back": "rolled back a release",
  };
  return map[action] ?? action.replaceAll(".", " ").replaceAll("_", " ");
}
