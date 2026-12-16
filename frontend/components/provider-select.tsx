"use client";

import { Sparkles } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { api, call } from "@/lib/api";
import { useApi } from "@/lib/hooks";

export const DEFAULT_PROVIDER = "default";

/** AI provider picker (Claude or GPT). Unconfigured providers are shown but disabled. */
export function ProviderSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (value: string) => void;
}) {
  const providers = useApi("ai-providers", () => call(api.GET("/api/ai/providers")));
  const list = providers.data ?? [];
  const anyConfigured = list.some((p) => p.configured);
  return (
    <div className="space-y-1">
      <Select value={value} onValueChange={onChange}>
        <SelectTrigger className="w-64" aria-label="AI provider">
          <Sparkles className="size-4 text-primary" />
          <SelectValue placeholder="AI provider" />
        </SelectTrigger>
        <SelectContent position="popper">
          <SelectItem value={DEFAULT_PROVIDER}>Default provider</SelectItem>
          {list.map((p) => (
            <SelectItem key={p.name} value={p.name} disabled={!p.configured}>
              {p.name === "anthropic" ? "Claude" : p.name === "openai" ? "GPT" : p.name}
              {p.model ? ` · ${p.model}` : ""}
              {!p.configured ? " (not configured)" : ""}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
      {providers.data && !anyConfigured && (
        <p className="max-w-md text-xs text-amber-700 dark:text-amber-400">
          No AI provider is configured. Run <code>ant auth login</code> or set
          ANTHROPIC_API_KEY (or OPENAI_API_KEY and OPENAI_MODEL) in backend/.env, then restart the
          backend.
        </p>
      )}
    </div>
  );
}

export function providerParam(value: string): "anthropic" | "openai" | null {
  return value === "anthropic" || value === "openai" ? value : null;
}
