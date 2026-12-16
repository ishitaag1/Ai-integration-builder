"use client";

import { Loader2 } from "lucide-react";

import { ErrorAlert, KeyValue, MethodBadge, Mono } from "@/components/common";
import { ToneBadge } from "@/components/status-badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ScrollArea } from "@/components/ui/scroll-area";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { api, call, type EndpointSpec } from "@/lib/api";
import { useApi } from "@/lib/hooks";

export function EndpointDialog({
  integrationId,
  endpoint,
  authSchemes,
  onClose,
}: {
  integrationId: string;
  endpoint: EndpointSpec | null;
  authSchemes: string[];
  onClose: () => void;
}) {
  // The summary spec already has fields; the full endpoint adds schemas and provenance.
  const full = useApi(
    endpoint ? `endpoint:${integrationId}:${endpoint.id}` : null,
    () =>
      call(
        api.GET("/api/integrations/{integration_id}/spec/endpoints/{endpoint_id}", {
          params: { path: { integration_id: integrationId, endpoint_id: endpoint!.id } },
        }),
      ),
  );
  const ep = full.data?.endpoint ?? endpoint;

  return (
    <Dialog open={!!endpoint} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[88vh] sm:max-w-3xl">
        {ep && (
          <>
            <DialogHeader>
              <DialogTitle className="flex items-center gap-2 font-mono text-base">
                <MethodBadge method={ep.method} /> {ep.path}
              </DialogTitle>
              <DialogDescription>{ep.summary ?? ep.id}</DialogDescription>
            </DialogHeader>
            <ErrorAlert error={full.error} />
            <ScrollArea className="max-h-[66vh] pr-3">
              <div className="space-y-5">
                <dl className="grid gap-3 sm:grid-cols-3">
                  <KeyValue label="Endpoint id">
                    <Mono>{ep.id}</Mono>
                  </KeyValue>
                  <KeyValue label="Access">
                    {ep.read_only ? (
                      <ToneBadge tone="success">read-only</ToneBadge>
                    ) : (
                      <ToneBadge tone="warning">writes data</ToneBadge>
                    )}
                  </KeyValue>
                  <KeyValue label="Auth">
                    {ep.security.length
                      ? ep.security
                          .map((s) => `${s.scheme}${s.scopes.length ? ` (${s.scopes.join(", ")})` : ""}`)
                          .join(", ")
                      : authSchemes.length
                        ? "API default"
                        : "None documented"}
                  </KeyValue>
                </dl>
                {ep.description && (
                  <p className="text-sm whitespace-pre-wrap text-muted-foreground">{ep.description}</p>
                )}

                {ep.pagination && (
                  <div className="rounded-lg border bg-muted/40 p-3 text-sm">
                    <p className="font-medium">Pagination · {ep.pagination.style}</p>
                    <p className="text-muted-foreground">
                      {[
                        ep.pagination.token_param && `token param ${ep.pagination.token_param}`,
                        ep.pagination.page_param && `page param ${ep.pagination.page_param}`,
                        ep.pagination.offset_param && `offset param ${ep.pagination.offset_param}`,
                        ep.pagination.size_param &&
                          `size param ${ep.pagination.size_param}${ep.pagination.size_max ? ` (max ${ep.pagination.size_max})` : ""}`,
                        ep.pagination.items_field && `items in ${ep.pagination.items_field}`,
                        ep.pagination.next_token_field && `next token at ${ep.pagination.next_token_field}`,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </p>
                  </div>
                )}

                <section className="space-y-2">
                  <h3 className="text-sm font-semibold">Parameters ({ep.parameters.length})</h3>
                  {ep.parameters.length === 0 ? (
                    <p className="text-sm text-muted-foreground">None.</p>
                  ) : (
                    <div className="overflow-hidden rounded-lg border">
                      <table className="w-full text-sm">
                        <thead className="bg-muted/60 text-left text-xs text-muted-foreground">
                          <tr>
                            <th className="px-3 py-2 font-medium">Name</th>
                            <th className="px-3 py-2 font-medium">In</th>
                            <th className="px-3 py-2 font-medium">Description</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y">
                          {ep.parameters.map((p) => (
                            <tr key={`${p.location}:${p.name}`}>
                              <td className="px-3 py-2 align-top">
                                <Mono>{p.name}</Mono>
                                {p.required && <span className="ml-1 text-xs text-red-600">required</span>}
                              </td>
                              <td className="px-3 py-2 align-top text-muted-foreground">{p.location}</td>
                              <td className="px-3 py-2 align-top text-muted-foreground">
                                {p.description ?? "—"}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </section>

                <section className="space-y-2">
                  <h3 className="text-sm font-semibold">Responses</h3>
                  {ep.responses.length === 0 ? (
                    <p className="text-sm text-muted-foreground">No responses documented.</p>
                  ) : (
                    <Tabs defaultValue={ep.responses[0].status}>
                      <TabsList className="flex-wrap">
                        {ep.responses.map((r) => (
                          <TabsTrigger key={r.status} value={r.status}>
                            {r.status}
                          </TabsTrigger>
                        ))}
                      </TabsList>
                      {ep.responses.map((r) => (
                        <TabsContent key={r.status} value={r.status} className="space-y-2">
                          {r.description && <p className="text-sm text-muted-foreground">{r.description}</p>}
                          {r.fields.length === 0 ? (
                            <p className="text-sm text-muted-foreground">No fields documented.</p>
                          ) : (
                            <ul className="divide-y rounded-lg border text-sm">
                              {r.fields.map((f) => (
                                <li key={f.path} className="flex flex-wrap items-baseline gap-2 px-3 py-1.5">
                                  <span className="font-mono text-[12px]">{f.path}</span>
                                  <span className="text-xs text-muted-foreground">
                                    {f.type}
                                    {f.format ? ` (${f.format})` : ""}
                                    {f.nullable ? " · nullable" : ""}
                                    {f.required ? " · required" : ""}
                                  </span>
                                </li>
                              ))}
                            </ul>
                          )}
                        </TabsContent>
                      ))}
                    </Tabs>
                  )}
                </section>

                <p className="text-xs text-muted-foreground">
                  Source: {ep.provenance.source}
                  {ep.provenance.pointer ? ` · ${ep.provenance.pointer}` : ""}
                  {full.isLoading && <Loader2 className="ml-2 inline size-3 animate-spin" />}
                </p>
              </div>
            </ScrollArea>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
