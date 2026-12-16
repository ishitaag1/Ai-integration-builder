"use client";

import { createContext, useContext } from "react";
import type { KeyedMutator } from "swr";

import type { Integration } from "@/lib/api";

export interface IntegrationContextValue {
  id: string;
  integration: Integration;
  busy: boolean;
  refresh: KeyedMutator<Integration>;
}

export const IntegrationContext = createContext<IntegrationContextValue | null>(null);

export function useIntegration(): IntegrationContextValue {
  const value = useContext(IntegrationContext);
  if (!value) throw new Error("useIntegration must be used inside an integration page");
  return value;
}
