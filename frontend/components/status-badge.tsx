import { Loader2 } from "lucide-react";

import type { IntegrationStatus } from "@/lib/api";
import { STATUS, TONE_CLASS, type Tone } from "@/lib/format";
import { cn } from "@/lib/utils";

export function ToneBadge({
  tone,
  children,
  spinning,
  className,
}: {
  tone: Tone;
  children: React.ReactNode;
  spinning?: boolean;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex h-6 items-center gap-1.5 rounded-full border px-2.5 text-xs font-medium whitespace-nowrap",
        TONE_CLASS[tone],
        className,
      )}
    >
      {spinning && <Loader2 className="size-3 animate-spin" aria-hidden />}
      {children}
    </span>
  );
}

export function StatusBadge({ status }: { status: IntegrationStatus }) {
  const info = STATUS[status] ?? { label: status, tone: "neutral" as Tone };
  return (
    <ToneBadge tone={info.tone} spinning={info.tone === "busy"}>
      {info.label}
    </ToneBadge>
  );
}

export function PassBadge({ passed, label }: { passed: boolean | null | undefined; label?: string }) {
  if (passed == null) return <ToneBadge tone="neutral">{label ?? "Not run"}</ToneBadge>;
  return (
    <ToneBadge tone={passed ? "success" : "danger"}>
      {label ?? (passed ? "Passed" : "Failed")}
    </ToneBadge>
  );
}

export function BasisBadge({ basis, assumptionId }: { basis: string; assumptionId?: string | null }) {
  return basis === "documented" ? (
    <ToneBadge tone="success" className="h-5 px-2 text-[11px]">
      Documented
    </ToneBadge>
  ) : (
    <ToneBadge tone="warning" className="h-5 px-2 text-[11px]">
      Inferred{assumptionId ? ` · ${assumptionId}` : ""}
    </ToneBadge>
  );
}
