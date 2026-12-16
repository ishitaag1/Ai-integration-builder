"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  Activity as ActivityIcon,
  CheckCircle2,
  Layers,
  Loader2,
  Plus,
  XCircle,
} from "lucide-react";

import { EmptyState, ErrorAlert, PageHeader } from "@/components/common";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api, call } from "@/lib/api";
import { actionLabel, BUSY, timeAgo } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { cn } from "@/lib/utils";

function Stat({
  label,
  value,
  icon: Icon,
  tone,
  hint,
}: {
  label: string;
  value: number | undefined;
  icon: React.ComponentType<{ className?: string }>;
  tone: string;
  hint: string;
}) {
  return (
    <Card>
      <CardContent className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <p className="text-sm text-muted-foreground">{label}</p>
          {value === undefined ? (
            <Skeleton className="h-8 w-12" />
          ) : (
            <p className="text-3xl font-semibold tabular-nums">{value}</p>
          )}
          <p className="text-xs text-muted-foreground">{hint}</p>
        </div>
        <span className={cn("flex size-9 items-center justify-center rounded-lg", tone)}>
          <Icon className="size-4" />
        </span>
      </CardContent>
    </Card>
  );
}

export function DashboardView() {
  const router = useRouter();
  const integrations = useApi(
    "integrations",
    () => call(api.GET("/api/integrations", { params: { query: { limit: 100 } } })),
    {
      refreshInterval: (data) => (data?.items.some((i) => BUSY.includes(i.status)) ? 3000 : 15000),
    },
  );
  const stats = useApi("dashboard-stats", () => call(api.GET("/api/dashboard/stats")), {
    refreshInterval: 10_000,
  });
  const names = new Map(integrations.data?.items.map((i) => [i.id, i.name]) ?? []);

  return (
    <div className="space-y-8">
      <PageHeader
        title="Dashboard"
        description="Every integration, its pipeline status, and what happened recently."
        actions={
          <Button asChild>
            <Link href="/integrations/new">
              <Plus /> Create integration
            </Link>
          </Button>
        }
      />
      <ErrorAlert error={integrations.error ?? stats.error} title="Cannot load the dashboard" />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Stat
          label="Total integrations"
          value={stats.data?.total_integrations}
          icon={Layers}
          tone="bg-primary/10 text-primary"
          hint="All integrations created"
        />
        <Stat
          label="Successful"
          value={stats.data?.successful_integrations}
          icon={CheckCircle2}
          tone="bg-emerald-100 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300"
          hint="Approved and deployed"
        />
        <Stat
          label="Failed"
          value={stats.data?.failed_integrations}
          icon={XCircle}
          tone="bg-red-100 text-red-700 dark:bg-red-950 dark:text-red-300"
          hint="Stopped on an error or failed checks"
        />
        <Stat
          label="In progress"
          value={stats.data?.in_progress_integrations}
          icon={Loader2}
          tone="bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300"
          hint="Somewhere in the pipeline"
        />
      </div>

      <div className="grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle>Integrations</CardTitle>
            <CardDescription>Open one to continue where it left off.</CardDescription>
          </CardHeader>
          <CardContent>
            {!integrations.data ? (
              <div className="space-y-2">
                {[0, 1, 2].map((i) => (
                  <Skeleton key={i} className="h-10" />
                ))}
              </div>
            ) : integrations.data.items.length === 0 ? (
              <EmptyState
                title="No integrations yet"
                description="Start with an API documentation URL, for example Calendly's developer docs."
                action={
                  <Button asChild size="sm">
                    <Link href="/integrations/new">
                      <Plus /> Create integration
                    </Link>
                  </Button>
                }
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>Application</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="text-right">Updated</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {integrations.data.items.map((i) => (
                    <TableRow
                      key={i.id}
                      className="cursor-pointer"
                      onClick={() => router.push(`/integrations/${i.id}`)}
                    >
                      <TableCell className="font-medium">
                        <Link href={`/integrations/${i.id}`} className="hover:underline">
                          {i.name}
                        </Link>
                        <p className="max-w-xs truncate text-xs text-muted-foreground">
                          {i.doc_url}
                        </p>
                      </TableCell>
                      <TableCell>{i.app_name ?? "—"}</TableCell>
                      <TableCell>
                        <StatusBadge status={i.status} />
                      </TableCell>
                      <TableCell className="text-right text-sm text-muted-foreground">
                        {timeAgo(i.updated_at)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2">
              <ActivityIcon className="size-4" /> Recent activity
            </CardTitle>
            <CardDescription>From the audit log.</CardDescription>
          </CardHeader>
          <CardContent>
            {!stats.data ? (
              <div className="space-y-3">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-8" />
                ))}
              </div>
            ) : stats.data.recent_activity.length === 0 ? (
              <p className="text-sm text-muted-foreground">Nothing yet.</p>
            ) : (
              <ol className="space-y-4">
                {stats.data.recent_activity.map((a) => (
                  <li key={a.id} className="flex gap-3 text-sm">
                    <span className="mt-1.5 size-2 shrink-0 rounded-full bg-primary/60" />
                    <div className="min-w-0">
                      <p>
                        <span className="font-medium">{a.actor}</span> {actionLabel(a.action)}
                      </p>
                      <p className="truncate text-xs text-muted-foreground">
                        {a.entity_id && names.get(a.entity_id) ? (
                          <Link href={`/integrations/${a.entity_id}`} className="hover:underline">
                            {names.get(a.entity_id)}
                          </Link>
                        ) : (
                          a.entity_type
                        )}{" "}
                        · {timeAgo(a.created_at)}
                      </p>
                    </div>
                  </li>
                ))}
              </ol>
            )}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
