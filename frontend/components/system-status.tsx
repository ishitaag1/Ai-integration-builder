"use client";

import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { api, call } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

function Row({
  label,
  state,
  detail,
}: {
  label: string;
  state: "ok" | "warn" | "down" | "loading";
  detail: string;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <div className="flex cursor-default items-center justify-between gap-2 text-xs">
          <span className="text-muted-foreground">{label}</span>
          <span className="flex items-center gap-1.5 font-medium">
            <span
              className={cn(
                "size-2 rounded-full",
                state === "ok" && "bg-emerald-500",
                state === "warn" && "bg-amber-500",
                state === "down" && "bg-red-500",
                state === "loading" && "animate-pulse bg-muted-foreground/40",
              )}
            />
            {state === "ok" ? "Ready" : state === "loading" ? "…" : state === "warn" ? "Setup needed" : "Offline"}
          </span>
        </div>
      </TooltipTrigger>
      <TooltipContent side="right" className="max-w-xs">
        {detail}
      </TooltipContent>
    </Tooltip>
  );
}

/** Live checks: backend reachable, an AI provider configured, Docker available. */
export function SystemStatus() {
  const health = useApi("health", () => call(api.GET("/api/health")), {
    refreshInterval: 30_000,
  });
  const providers = useApi("ai-providers", () => call(api.GET("/api/ai/providers")), {
    refreshInterval: 60_000,
  });
  const sandbox = useApi("sandbox-status", () => call(api.GET("/api/sandbox/status")), {
    refreshInterval: 30_000,
  });

  const backendDown = !!health.error;
  const configured = providers.data?.filter((p) => p.configured) ?? [];

  return (
    <div className="space-y-2">
      <p className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">
        System
      </p>
      <Row
        label="Backend API"
        state={health.data ? "ok" : backendDown ? "down" : "loading"}
        detail={
          backendDown
            ? "Cannot reach the backend. Start it with uvicorn (see README)."
            : "FastAPI backend is reachable."
        }
      />
      <Row
        label="AI provider"
        state={
          backendDown
            ? "down"
            : !providers.data
              ? "loading"
              : configured.length
                ? "ok"
                : "warn"
        }
        detail={
          configured.length
            ? `Configured: ${configured.map((p) => `${p.name} (${p.model})`).join(", ")}`
            : "No AI credentials. Run `ant auth login` or set ANTHROPIC_API_KEY in backend/.env. Planning, code generation and corrections need it."
        }
      />
      <Row
        label="Docker sandbox"
        state={
          backendDown ? "down" : !sandbox.data ? "loading" : sandbox.data.available ? "ok" : "warn"
        }
        detail={
          sandbox.data?.available
            ? `Docker ${sandbox.data.docker_version} is available for sandbox tests.`
            : (sandbox.data?.message ?? "Docker status unknown.")
        }
      />
    </div>
  );
}
