"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { LayoutDashboard, PlusCircle } from "lucide-react";

import { cn } from "@/lib/utils";

const LINKS = [
  { href: "/", label: "Dashboard", icon: LayoutDashboard },
  { href: "/integrations/new", label: "New integration", icon: PlusCircle },
];

function Links({ active }: { active: string | null }) {
  return (
    <nav className="space-y-1 px-3">
      {LINKS.map(({ href, label, icon: Icon }) => (
        <Link
          key={href}
          href={href}
          className={cn(
            "flex items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium text-muted-foreground transition-colors hover:bg-sidebar-accent hover:text-foreground",
            active === href && "bg-sidebar-accent text-foreground",
          )}
        >
          <Icon className="size-4" />
          {label}
        </Link>
      ))}
    </nav>
  );
}

export function NavLinks() {
  const pathname = usePathname();
  const active =
    pathname === "/" || pathname.startsWith("/integrations/") && pathname !== "/integrations/new"
      ? "/"
      : pathname;
  return <Links active={active} />;
}

export function NavLinksFallback() {
  return <Links active={null} />;
}
