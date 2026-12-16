"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import {
  ArrowRight,
  Bot,
  FileCode2,
  FileText,
  Folder,
  Loader2,
  Sparkles,
  Wrench,
} from "lucide-react";
import { toast } from "sonner";

import { EmptyState, ErrorAlert, Mono } from "@/components/common";
import { CodeView } from "@/components/code-view";
import { DEFAULT_PROVIDER, ProviderSelect, providerParam } from "@/components/provider-select";
import { StageTimeline } from "@/components/stage-timeline";
import { ToneBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ScrollArea } from "@/components/ui/scroll-area";
import { api, call, callOrNull, type Artifact } from "@/lib/api";
import { bytes, dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

import { useIntegration } from "../integration-context";

const BEFORE_PLAN = ["draft", "analyzing", "analyzed", "configured", "planning", "plan_review"];

export function CodeGenerationView() {
  const { id, integration, refresh } = useIntegration();
  const generating = integration.status === "generating";
  const [provider, setProvider] = useState(DEFAULT_PROVIDER);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [selected, setSelected] = useState<string | null>(null);

  const runs = useApi(
    `runs:generation:${id}`,
    () =>
      call(
        api.GET("/api/integrations/{integration_id}/runs", {
          params: { path: { integration_id: id }, query: { kind: "generation", limit: 1 } },
        }),
      ),
    { refreshInterval: generating ? 1500 : 0 },
  );
  const artifacts = useApi(`artifacts:${id}:${integration.updated_at}`, () =>
    callOrNull(
      api.GET("/api/integrations/{integration_id}/artifacts", {
        params: { path: { integration_id: id } },
      }),
    ),
  );

  const files = artifacts.data?.files ?? [];
  const current = selected && files.some((f) => f.path === selected) ? selected : (files.find((f) => f.generated_by === "ai")?.path ?? files[0]?.path ?? null);
  const version = files[0]?.version;
  const aiCount = files.filter((f) => f.generated_by === "ai").length;

  async function generate() {
    setStarting(true);
    setError(null);
    try {
      await call(
        api.POST("/api/integrations/{integration_id}/generate", {
          params: { path: { integration_id: id } },
          body: { provider: providerParam(provider) },
        }),
      );
      await refresh();
      await runs.mutate();
      toast.success("Code generation started");
    } catch (e) {
      setError(e);
    } finally {
      setStarting(false);
    }
  }

  if (BEFORE_PLAN.includes(integration.status) && !artifacts.data) {
    return (
      <EmptyState
        icon={FileCode2}
        title="Approve a plan first"
        description="Code is generated only from a plan a person has reviewed and approved."
        action={
          <Button asChild size="sm" variant="outline">
            <Link href={`/integrations/${id}/configure`}>Go to configuration</Link>
          </Button>
        }
      />
    );
  }

  const run = runs.data?.[0];

  return (
    <div className="space-y-6">
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="space-y-1">
              <CardTitle>Code generation</CardTitle>
              <CardDescription>
                Infrastructure files (client, auth, pagination, errors, logging, config, tests)
                come from reviewed templates. AI writes one data module and its tests per category,
                which are checked against the approved plan before they are accepted.
              </CardDescription>
            </div>
            <div className="flex flex-wrap items-start gap-3">
              <ProviderSelect value={provider} onChange={setProvider} />
              <Button
                onClick={generate}
                disabled={starting || generating || integration.status !== "plan_approved" && !artifacts.data}
                variant={artifacts.data ? "outline" : "default"}
              >
                {starting || generating ? <Loader2 className="animate-spin" /> : <Sparkles />}
                {artifacts.data ? "Generate again" : "Generate code"}
              </Button>
            </div>
          </div>
        </CardHeader>
        {(generating || run?.status === "failed") && run && (
          <CardContent>
            <StageTimeline stages={run.stages} expected={["code_generation", "static_validation"]} />
          </CardContent>
        )}
      </Card>
      <ErrorAlert error={error ?? artifacts.error} />

      {artifacts.data && files.length > 0 && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
              <Mono>{artifacts.data.package}</Mono>
              <span>· code version {version}</span>
              <span>· {files.length} files</span>
              <ToneBadge tone="busy">
                <Bot className="size-3" /> {aiCount} AI-written
              </ToneBadge>
              <ToneBadge tone="neutral">
                <Wrench className="size-3" /> {files.length - aiCount} from templates
              </ToneBadge>
              <span>· generated {dateTime(artifacts.data.created_at)}</span>
            </div>
            <Button asChild size="sm">
              <Link href={`/integrations/${id}/testing`}>
                Validation and tests <ArrowRight />
              </Link>
            </Button>
          </div>
          <div className="grid gap-4 lg:grid-cols-[280px_1fr]">
            <Card className="py-2">
              <ScrollArea className="h-[620px]">
                <FileTree files={files} selected={current} onSelect={setSelected} />
              </ScrollArea>
            </Card>
            {current && <FilePreview integrationId={id} file={files.find((f) => f.path === current)!} />}
          </div>
        </>
      )}
    </div>
  );
}

function FileTree({
  files,
  selected,
  onSelect,
}: {
  files: Artifact[];
  selected: string | null;
  onSelect: (path: string) => void;
}) {
  const groups = useMemo(() => {
    const map = new Map<string, Artifact[]>();
    for (const f of files) {
      const dir = f.path.includes("/") ? f.path.slice(0, f.path.lastIndexOf("/")) : "";
      map.set(dir, [...(map.get(dir) ?? []), f]);
    }
    return [...map.entries()].sort(([a], [b]) => (a === "" ? -1 : b === "" ? 1 : a.localeCompare(b)));
  }, [files]);

  return (
    <div className="px-2 text-sm">
      {groups.map(([dir, items]) => (
        <div key={dir || "root"} className="mb-2">
          {dir && (
            <p className="flex items-center gap-1.5 px-2 py-1 text-xs font-medium text-muted-foreground">
              <Folder className="size-3.5" /> {dir}/
            </p>
          )}
          {items.map((f) => {
            const name = f.path.slice(f.path.lastIndexOf("/") + 1);
            return (
              <button
                key={f.path}
                type="button"
                onClick={() => onSelect(f.path)}
                className={cn(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left hover:bg-muted",
                  dir && "pl-5",
                  selected === f.path && "bg-primary/10 text-primary hover:bg-primary/10",
                )}
              >
                {f.path.endsWith(".py") ? (
                  <FileCode2 className="size-3.5 shrink-0" />
                ) : (
                  <FileText className="size-3.5 shrink-0" />
                )}
                <span className="min-w-0 flex-1 truncate font-mono text-[12.5px]">{name}</span>
                {f.generated_by === "ai" && (
                  <Bot className="size-3.5 shrink-0 text-indigo-500" aria-label="AI-written" />
                )}
              </button>
            );
          })}
        </div>
      ))}
    </div>
  );
}

function FilePreview({ integrationId, file }: { integrationId: string; file: Artifact }) {
  const content = useApi(`artifact:${integrationId}:${file.path}:${file.sha256}`, () =>
    call(
      api.GET("/api/integrations/{integration_id}/artifacts/file", {
        params: { path: { integration_id: integrationId }, query: { path: file.path } },
      }),
    ),
  );
  return (
    <Card className="min-w-0 gap-0 py-0">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b px-4 py-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate font-mono text-sm font-medium">{file.path}</span>
          {file.generated_by === "ai" ? (
            <ToneBadge tone="busy">
              <Bot className="size-3" /> AI-written
            </ToneBadge>
          ) : (
            <ToneBadge tone="neutral">
              <Wrench className="size-3" /> Template
            </ToneBadge>
          )}
        </div>
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <span>{bytes(file.size_bytes)}</span>
          <span className="font-mono" title={file.sha256}>
            sha256 {file.sha256.slice(0, 12)}
          </span>
        </div>
      </div>
      {(file.purpose || file.endpoints_used.length > 0) && (
        <div className="flex flex-wrap items-center gap-2 border-b bg-muted/30 px-4 py-2 text-xs text-muted-foreground">
          {file.purpose && <span>{file.purpose}</span>}
          {file.endpoints_used.map((e) => (
            <Mono key={e}>{e}</Mono>
          ))}
        </div>
      )}
      <ErrorAlert error={content.error} />
      <div className="max-h-[560px] overflow-auto">
        {content.data ? (
          <CodeView code={content.data.content} path={file.path} />
        ) : (
          <CodeView code="" path={file.path} />
        )}
      </div>
    </Card>
  );
}
