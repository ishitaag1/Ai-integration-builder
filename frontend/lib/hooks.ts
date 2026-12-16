"use client";

import { useEffect, useState } from "react";
import useSWR, { type SWRConfiguration } from "swr";

import { DEFAULT_ACTOR, getActor } from "./api";

/**
 * Fetch with SWR. `key` null disables the request. `refreshInterval` polls while a step
 * runs; pass 0 to stop.
 */
export function useApi<T>(
  key: string | null,
  fetcher: () => Promise<T>,
  options: SWRConfiguration<T> = {},
) {
  return useSWR<T>(key, fetcher, { revalidateOnFocus: true, ...options });
}

export function useActor(): string {
  const [actor, setActorState] = useState(DEFAULT_ACTOR);
  useEffect(() => {
    const update = () => setActorState(getActor());
    update();
    window.addEventListener("studio-actor", update);
    window.addEventListener("storage", update);
    return () => {
      window.removeEventListener("studio-actor", update);
      window.removeEventListener("storage", update);
    };
  }, []);
  return actor;
}
