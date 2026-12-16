"use client";

import { useEffect, useState } from "react";

import { Skeleton } from "@/components/ui/skeleton";

function language(path: string): string {
  if (path.endsWith(".py")) return "python";
  if (path.endsWith(".toml")) return "toml";
  if (path.endsWith(".md")) return "markdown";
  if (path.endsWith(".json")) return "json";
  if (path.endsWith(".diff") || path.endsWith(".patch")) return "diff";
  if (path.includes(".env")) return "dotenv";
  return "text";
}

/** Syntax-highlighted, read-only code. Shiki is loaded on demand to keep pages light. */
export function CodeView({ code, path, lang }: { code: string; path: string; lang?: string }) {
  const key = `${lang ?? language(path)}:${code}`;
  const [rendered, setRendered] = useState<{ key: string; html: string } | null>(null);
  const html = rendered?.key === key ? rendered.html : null;

  useEffect(() => {
    let cancelled = false;
    import("shiki")
      .then(({ codeToHtml }) =>
        codeToHtml(code, {
          lang: lang ?? language(path),
          themes: { light: "github-light", dark: "github-dark" },
        }),
      )
      .then((out) => !cancelled && setRendered({ key, html: out }))
      .catch(() => !cancelled && setRendered({ key, html: "" }));
    return () => {
      cancelled = true;
    };
  }, [code, path, lang, key]);

  if (html === null) {
    return (
      <div className="space-y-2 p-4">
        {[80, 60, 72, 40, 66].map((w, i) => (
          <Skeleton key={i} className="h-3.5" style={{ width: `${w}%` }} />
        ))}
      </div>
    );
  }
  if (html === "") {
    return <pre className="overflow-auto p-4 font-mono text-[13px] leading-relaxed">{code}</pre>;
  }
  return (
    <div
      className="code-view overflow-auto text-[13px] leading-relaxed [&_pre]:min-w-full [&_pre]:w-max [&_pre]:p-4 [&_pre]:!bg-transparent"
      // Shiki escapes the source; the content is our own generated files.
      dangerouslySetInnerHTML={{ __html: html }}
    />
  );
}
