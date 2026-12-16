import Link from "next/link";
import { Suspense } from "react";
import { Workflow } from "lucide-react";

import { ActorSwitch } from "@/components/actor-switch";
import { NavLinks, NavLinksFallback } from "@/components/nav-links";
import { SystemStatus } from "@/components/system-status";

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <div className="flex min-h-screen w-full">
      <aside className="sticky top-0 hidden h-screen w-64 shrink-0 flex-col border-r bg-sidebar md:flex">
        <Link href="/" className="flex items-center gap-2.5 px-5 py-5">
          <span className="flex size-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
            <Workflow className="size-4" />
          </span>
          <span className="leading-tight">
            <span className="block text-sm font-semibold">AI Integration Studio</span>
            <span className="block text-xs text-muted-foreground">CloudEagle prototype</span>
          </span>
        </Link>
        <Suspense fallback={<NavLinksFallback />}>
          <NavLinks />
        </Suspense>
        <div className="mt-auto border-t p-4">
          <SystemStatus />
        </div>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between gap-4 border-b bg-background/85 px-6 backdrop-blur">
          <Link href="/" className="flex items-center gap-2 font-semibold md:hidden">
            <Workflow className="size-4 text-primary" /> Studio
          </Link>
          <p className="hidden text-sm text-muted-foreground md:block">
            Generate, verify and approve SaaS integrations from API documentation.
          </p>
          <ActorSwitch />
        </header>
        <main className="mx-auto w-full max-w-7xl flex-1 px-6 py-8">{children}</main>
      </div>
    </div>
  );
}
