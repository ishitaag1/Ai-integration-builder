"use client";

import { Wand2 } from "lucide-react";

import { Mono } from "@/components/common";
import { CodeView } from "@/components/code-view";
import { ToneBadge } from "@/components/status-badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { Correction } from "@/lib/api";
import { dateTime } from "@/lib/format";

export function CorrectionHistory({ corrections }: { corrections: Correction[] }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Wand2 className="size-4" /> AI corrections
        </CardTitle>
        <CardDescription>
          Each correction: the evidence the AI was given, the files it changed, and the exact diff.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {corrections.map((c) => {
          const evidence = c.evidence as { by_category?: Record<string, string[]> };
          const notes = c.notes as Record<string, string[]>;
          const diffs = c.diffs as Record<string, string>;
          return (
            <div key={c.run_id} className="space-y-3 rounded-lg border p-4">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <ToneBadge
                  tone={c.run_status === "succeeded" ? "success" : c.run_status === "running" ? "busy" : "danger"}
                  spinning={c.run_status === "running"}
                >
                  {c.run_status}
                </ToneBadge>
                <span className="font-medium">
                  Version {c.from_version}
                  {c.new_version ? ` → ${c.new_version}` : ""}
                </span>
                <span className="text-muted-foreground">
                  {c.ai_provider} · {c.ai_model} · {dateTime(c.started_at)}
                </span>
              </div>
              {c.error && <p className="text-sm text-red-600">{c.error}</p>}
              {evidence.by_category && (
                <details className="text-sm">
                  <summary className="cursor-pointer text-muted-foreground">
                    Evidence sent ({Object.keys(evidence.by_category).join(", ")})
                  </summary>
                  <pre className="mt-2 max-h-60 overflow-auto rounded-md bg-muted/40 p-3 font-mono text-[12px] whitespace-pre-wrap">
                    {Object.entries(evidence.by_category)
                      .map(([cat, items]) => `## ${cat}\n${items.join("\n\n")}`)
                      .join("\n\n")}
                  </pre>
                </details>
              )}
              {c.template_problems.length > 0 && (
                <p className="text-sm text-muted-foreground">
                  Not correctable by AI (template files): {c.template_problems.length} problem(s).
                </p>
              )}
              {Object.entries(notes).map(([cat, list]) =>
                list.length ? (
                  <p key={cat} className="text-sm text-muted-foreground">
                    <Mono>{cat}</Mono> AI notes: {list.join(" ")}
                  </p>
                ) : null,
              )}
              {Object.entries(diffs).map(([path, diff]) => (
                <div key={path} className="overflow-hidden rounded-md border">
                  <p className="border-b bg-muted/40 px-3 py-1.5 font-mono text-xs">{path}</p>
                  <div className="max-h-80 overflow-auto">
                    <CodeView code={diff} path={`${path}.diff`} lang="diff" />
                  </div>
                </div>
              ))}
            </div>
          );
        })}
      </CardContent>
    </Card>
  );
}
