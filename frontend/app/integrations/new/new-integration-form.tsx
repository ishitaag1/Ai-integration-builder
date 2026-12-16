"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { FileSearch, Loader2, ShieldCheck } from "lucide-react";
import { toast } from "sonner";

import { ErrorAlert, PageHeader } from "@/components/common";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, call } from "@/lib/api";

const EXAMPLE = {
  name: "Calendly users and usage",
  app_name: "Calendly",
  doc_url: "https://developer.calendly.com/api-docs/4b402d5ab3edd-calendly-developer",
};

const STEPS = [
  "Fetch the documentation (public HTTPS only; private and internal addresses are blocked)",
  "Find the OpenAPI specification or documentation pages",
  "Extract endpoints, authentication, parameters, schemas, pagination and rate limits",
  "Record gaps where the documentation is silent, instead of guessing",
];

export function NewIntegrationForm() {
  const router = useRouter();
  const [form, setForm] = useState({ name: "", app_name: "", doc_url: "" });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const integration = await call(
        api.POST("/api/integrations", {
          body: {
            name: form.name.trim(),
            app_name: form.app_name.trim() || null,
            doc_url: form.doc_url.trim(),
          },
        }),
      );
      await call(
        api.POST("/api/integrations/{integration_id}/analyze", {
          params: { path: { integration_id: integration.id } },
        }),
      );
      toast.success("Integration created. Analyzing the documentation…");
      router.push(`/integrations/${integration.id}`);
    } catch (err) {
      setError(err);
      setSubmitting(false);
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-8">
      <PageHeader
        title="New integration"
        description="Point the studio at an application's API documentation. Nothing is generated until you review what was found."
      />
      <div className="grid gap-6 md:grid-cols-5">
        <Card className="md:col-span-3">
          <CardHeader>
            <CardTitle>Application and documentation</CardTitle>
            <CardDescription>
              The URL can be a docs page, an OpenAPI file, or a developer portal home page.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <form onSubmit={submit} className="space-y-5">
              <div className="space-y-2">
                <Label htmlFor="name">Integration name</Label>
                <Input
                  id="name"
                  required
                  maxLength={200}
                  placeholder="Calendly users and usage"
                  value={form.name}
                  onChange={(e) => setForm({ ...form, name: e.target.value })}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="app">Application</Label>
                <Input
                  id="app"
                  maxLength={200}
                  placeholder="Calendly"
                  value={form.app_name}
                  onChange={(e) => setForm({ ...form, app_name: e.target.value })}
                />
              </div>
              <div className="space-y-2">
                <Label htmlFor="url">API documentation URL</Label>
                <Input
                  id="url"
                  required
                  type="url"
                  maxLength={2048}
                  placeholder="https://developer.example.com/api-docs"
                  value={form.doc_url}
                  onChange={(e) => setForm({ ...form, doc_url: e.target.value })}
                />
              </div>
              <ErrorAlert error={error} title="Could not start the analysis" />
              <div className="flex flex-wrap items-center gap-3">
                <Button type="submit" disabled={submitting}>
                  {submitting ? <Loader2 className="animate-spin" /> : <FileSearch />}
                  Analyze documentation
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  onClick={() => setForm(EXAMPLE)}
                  disabled={submitting}
                >
                  Use the Calendly example
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>
        <Card className="md:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ShieldCheck className="size-4 text-primary" /> What happens next
            </CardTitle>
          </CardHeader>
          <CardContent>
            <ol className="space-y-3 text-sm">
              {STEPS.map((step, i) => (
                <li key={step} className="flex gap-3">
                  <span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-medium">
                    {i + 1}
                  </span>
                  <span className="text-muted-foreground">{step}</span>
                </li>
              ))}
            </ol>
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
