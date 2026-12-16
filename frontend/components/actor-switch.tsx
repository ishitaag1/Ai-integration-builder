"use client";

import { UserRound } from "lucide-react";

import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { setActor } from "@/lib/api";
import { useActor } from "@/lib/hooks";

const PEOPLE = [
  { id: "alice@example.com", label: "Alice · integration engineer" },
  { id: "bob@example.com", label: "Bob · customer approver" },
];

/**
 * There is no sign-in yet: the identity is sent as the X-Actor header and recorded in the
 * audit log. Switching lets one person demonstrate the two-person approval rule.
 */
export function ActorSwitch() {
  const actor = useActor();
  return (
    <div className="flex items-center gap-2">
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="hidden cursor-help items-center gap-1 rounded-full border border-dashed px-2 py-0.5 text-[11px] text-muted-foreground sm:inline-flex">
            Demo identity
          </span>
        </TooltipTrigger>
        <TooltipContent className="max-w-xs">
          No sign-in in this prototype. Actions are recorded in the audit log under the person
          chosen here. A deployment must be approved by someone other than its requester.
        </TooltipContent>
      </Tooltip>
      <Select value={actor} onValueChange={setActor}>
        <SelectTrigger size="sm" className="w-64" aria-label="Acting as">
          <UserRound className="size-4 text-muted-foreground" />
          <SelectValue />
        </SelectTrigger>
        <SelectContent position="popper" align="end">
          <SelectGroup>
            <SelectLabel>Acting as</SelectLabel>
            {PEOPLE.map((p) => (
              <SelectItem key={p.id} value={p.id}>
                {p.label}
              </SelectItem>
            ))}
          </SelectGroup>
        </SelectContent>
      </Select>
    </div>
  );
}
