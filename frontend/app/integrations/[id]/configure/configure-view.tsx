"use client";

import { useState } from "react";
import { Loader2, Lock, Plus, Save, Sparkles, X } from "lucide-react";
import { toast } from "sonner";

import { ErrorAlert, Mono } from "@/components/common";
import { DEFAULT_PROVIDER, ProviderSelect, providerParam } from "@/components/provider-select";
import { StageTimeline } from "@/components/stage-timeline";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { api, call, callOrNull } from "@/lib/api";
import { useApi } from "@/lib/hooks";

import { useIntegration } from "../integration-context";
import { PlanReview } from "./plan-review";

const SUGGESTED = [
  { id: "users", label: "Users", hint: "People in the account: names, emails, roles" },
  { id: "usage", label: "Usage", hint: "Activity data, as the documentation defines it" },
];
const AUTO = "__auto__";
const CATEGORY = /^[a-z][a-z0-9_]{1,30}$/;

export function ConfigureView() {
  const { id, integration, refresh } = useIntegration();
  const analyzed = !["draft", "analyzing"].includes(integration.status);

  const config = useApi(`config:${id}`, () =>
    callOrNull(
      api.GET("/api/integrations/{integration_id}/config", {
        params: { path: { integration_id: id } },
      }),
    ),
  );
  const spec = useApi(analyzed ? `spec:${id}:${integration.updated_at}` : null, () =>
    callOrNull(
      api.GET("/api/integrations/{integration_id}/spec", {
        params: { path: { integration_id: id }, query: { view: "summary" } },
      }),
    ),
  );
  const planning = integration.status === "planning";
  const planRuns = useApi(
    `runs:planning:${id}`,
    () =>
      call(
        api.GET("/api/integrations/{integration_id}/runs", {
          params: { path: { integration_id: id }, query: { kind: "planning", limit: 1 } },
        }),
      ),
    { refreshInterval: planning ? 1500 : 0 },
  );
  const plan = useApi(`plan:${id}:${integration.updated_at}`, () =>
    callOrNull(
      api.GET("/api/integrations/{integration_id}/plan", {
        params: { path: { integration_id: id } },
      }),
    ),
  );

  const [categories, setCategories] = useState<string[]>(["users", "usage"]);
  const [custom, setCustom] = useState("");
  const [authScheme, setAuthScheme] = useState(AUTO);
  const [provider, setProvider] = useState(DEFAULT_PROVIDER);
  const [saving, setSaving] = useState(false);
  const [requesting, setRequesting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  // Load the saved configuration into the form when it arrives or changes on the server.
  const [syncedAt, setSyncedAt] = useState<string | null>(null);
  if (config.data && config.data.updated_at !== syncedAt) {
    setSyncedAt(config.data.updated_at);
    setCategories(config.data.data_categories);
    setAuthScheme(config.data.auth_scheme ?? AUTO);
  }

  const saved = config.data;
  const dirty =
    !saved ||
    saved.data_categories.join(",") !== categories.join(",") ||
    (saved.auth_scheme ?? AUTO) !== authScheme;

  function toggle(cat: string, on: boolean) {
    setCategories((prev) => (on ? [...prev, cat] : prev.filter((c) => c !== cat)));
  }

  function addCustom() {
    const value = custom.trim().toLowerCase();
    if (!CATEGORY.test(value)) {
      toast.error("Use 2–31 lowercase letters, digits or underscores, starting with a letter.");
      return;
    }
    if (!categories.includes(value)) setCategories([...categories, value]);
    setCustom("");
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const result = await call(
        api.PUT("/api/integrations/{integration_id}/config", {
          params: { path: { integration_id: id } },
          body: {
            data_categories: categories,
            auth_scheme: authScheme === AUTO ? null : authScheme,
            language: "python",
            read_only: true,
          },
        }),
      );
      await config.mutate(result, { revalidate: false });
      await refresh();
      toast.success(
        result.superseded_plans
          ? `Configuration saved. ${result.superseded_plans} earlier plan(s) no longer apply.`
          : "Configuration saved",
      );
    } catch (e) {
      setError(e);
    } finally {
      setSaving(false);
    }
  }

  async function requestPlan(feedback?: string | null) {
    setRequesting(true);
    setError(null);
    try {
      await call(
        api.POST("/api/integrations/{integration_id}/plan", {
          params: { path: { integration_id: id } },
          body: { provider: providerParam(provider), feedback: feedback ?? null },
        }),
      );
      await refresh();
      await planRuns.mutate();
      toast.success("Planning started");
    } catch (e) {
      setError(e);
    } finally {
      setRequesting(false);
    }
  }

  if (!analyzed) {
    return (
      <Card>
        <CardContent className="py-10 text-center text-sm text-muted-foreground">
          Configuration becomes available after the documentation has been analyzed.
        </CardContent>
      </Card>
    );
  }

  const schemes = spec.data?.spec.auth_schemes ?? [];
  const latestRun = planRuns.data?.[0];

  return (
    <div className="space-y-6">
      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Data selection</CardTitle>
            <CardDescription>
              What the integration should retrieve. The AI maps each category to documented
              endpoints, or marks it unsupported. It never invents endpoints.
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2">
              {SUGGESTED.map((c) => (
                <label
                  key={c.id}
                  className="flex cursor-pointer items-start gap-3 rounded-lg border p-3 has-[[data-state=checked]]:border-primary has-[[data-state=checked]]:bg-primary/5"
                >
                  <Checkbox
                    checked={categories.includes(c.id)}
                    onCheckedChange={(v) => toggle(c.id, v === true)}
                    className="mt-0.5"
                  />
                  <span>
                    <span className="block text-sm font-medium">{c.label}</span>
                    <span className="block text-xs text-muted-foreground">{c.hint}</span>
                  </span>
                </label>
              ))}
            </div>
            {categories.filter((c) => !SUGGESTED.some((s) => s.id === c)).length > 0 && (
              <div className="flex flex-wrap gap-2">
                {categories
                  .filter((c) => !SUGGESTED.some((s) => s.id === c))
                  .map((c) => (
                    <span key={c} className="inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-sm">
                      <Mono className="bg-transparent px-0">{c}</Mono>
                      <button type="button" onClick={() => toggle(c, false)} aria-label={`Remove ${c}`}>
                        <X className="size-3.5 text-muted-foreground hover:text-foreground" />
                      </button>
                    </span>
                  ))}
              </div>
            )}
            <div className="flex max-w-md gap-2">
              <Input
                placeholder="Another category, e.g. event_types"
                value={custom}
                onChange={(e) => setCustom(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && (e.preventDefault(), addCustom())}
              />
              <Button type="button" variant="outline" onClick={addCustom} disabled={!custom.trim()}>
                <Plus /> Add
              </Button>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle>Integration settings</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4">
            <div className="space-y-2">
              <Label>Authentication</Label>
              <Select value={authScheme} onValueChange={setAuthScheme}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent position="popper">
                  <SelectItem value={AUTO}>Let the plan choose a documented scheme</SelectItem>
                  {schemes.map((s) => (
                    <SelectItem key={s.name} value={s.name}>
                      {s.name} ({s.type}
                      {s.scheme ? ` ${s.scheme}` : ""})
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <p className="text-xs text-muted-foreground">
                Credentials are read from environment variables at runtime and never stored in
                generated code.
              </p>
            </div>
            <div className="space-y-2">
              <Label>Language</Label>
              <Select value="python" disabled>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="python">Python 3.11+</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="flex items-start gap-2 rounded-lg border bg-muted/40 p-3 text-sm">
              <Lock className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
              <span>
                <span className="font-medium">Read-only</span>
                <span className="block text-xs text-muted-foreground">
                  Only GET endpoints can be planned. Write operations are not supported.
                </span>
              </span>
            </div>
          </CardContent>
        </Card>
      </div>

      <ErrorAlert error={error ?? config.error} />

      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border bg-card p-4">
        <div className="text-sm text-muted-foreground">
          {dirty
            ? "Save the configuration to plan with it. Saving a change sets aside earlier plans."
            : "Configuration saved. Ask the AI for a plan; you review it before any code is written."}
        </div>
        <div className="flex flex-wrap items-center gap-3">
          {dirty ? (
            <Button onClick={save} disabled={saving || categories.length === 0}>
              {saving ? <Loader2 className="animate-spin" /> : <Save />} Save configuration
            </Button>
          ) : (
            <>
              <ProviderSelect value={provider} onChange={setProvider} />
              <Button
                onClick={() => requestPlan()}
                disabled={requesting || planning || ["generating", "validating", "testing", "correcting"].includes(integration.status)}
              >
                {requesting || planning ? <Loader2 className="animate-spin" /> : <Sparkles />}
                {plan.data ? "Plan again" : "Generate plan"}
              </Button>
            </>
          )}
        </div>
      </div>

      {latestRun && (planning || latestRun.status === "failed") && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Planning run</CardTitle>
            <CardDescription>
              {latestRun.ai_provider ? `${latestRun.ai_provider} · ${latestRun.ai_model}` : ""}
            </CardDescription>
          </CardHeader>
          <CardContent>
            <StageTimeline stages={latestRun.stages} expected={["planning"]} />
          </CardContent>
        </Card>
      )}

      {plan.data && (
        <PlanReview
          integrationId={id}
          plan={plan.data}
          onChanged={async () => {
            await plan.mutate();
            await refresh();
          }}
          onReplan={(feedback) => requestPlan(feedback)}
          replanDisabled={requesting || planning}
        />
      )}
    </div>
  );
}
