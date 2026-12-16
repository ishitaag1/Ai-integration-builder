/**
 * Typed client for the FastAPI backend.
 *
 * Types come from the backend's OpenAPI schema (`npm run gen:api` regenerates
 * lib/api-schema.d.ts), so a backend change that breaks the UI fails the type check.
 */
import createClient from "openapi-fetch";

import type { components, paths } from "./api-schema";

export type Schemas = components["schemas"];
export type Integration = Schemas["IntegrationOut"];
export type IntegrationStatus = Schemas["IntegrationStatus"];
export type ApiSpec = Schemas["ApiSpec"];
export type EndpointSpec = Schemas["EndpointSpec"];
export type PlanOut = Schemas["PlanOut"];
export type RunOut = Schemas["RunOut"];
export type ValidationReport = Schemas["ValidationReportOut"];
export type TestReport = Schemas["TestReportOut"];
export type Job = Schemas["JobOut"];
export type Correction = Schemas["CorrectionOut"];
export type Readiness = Schemas["ReadinessOut"];
export type Deployment = Schemas["DeploymentOut"];
export type Artifact = Schemas["ArtifactOut"];
export type Activity = Schemas["ActivityOut"];

export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const ACTOR_KEY = "studio.actor";
export const DEFAULT_ACTOR = "alice@example.com";

/** Demo identity sent as X-Actor (no real sign-in yet; see the header's identity switch). */
export function getActor(): string {
  if (typeof window === "undefined") return DEFAULT_ACTOR;
  return window.localStorage.getItem(ACTOR_KEY) || DEFAULT_ACTOR;
}

export function setActor(actor: string) {
  window.localStorage.setItem(ACTOR_KEY, actor);
  window.dispatchEvent(new Event("studio-actor"));
}

export const api = createClient<paths>({ baseUrl: API_URL });

api.use({
  onRequest({ request }) {
    request.headers.set("X-Actor", getActor());
    return request;
  },
});

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

function detailMessage(error: unknown): string {
  if (!error || typeof error !== "object") return "Request failed";
  const detail = (error as { detail?: unknown }).detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => (typeof d === "object" && d && "msg" in d ? String(d.msg) : String(d)))
      .join("; ");
  }
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message: unknown }).message);
  }
  return "Request failed";
}

/** Unwrap an openapi-fetch result: return data, or throw ApiError with the server's detail. */
export async function call<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  let result;
  try {
    result = await promise;
  } catch {
    throw new ApiError(
      `Cannot reach the backend at ${API_URL}. Is it running?`,
      0,
    );
  }
  const { data, error, response } = result;
  if (error !== undefined || !response.ok) {
    throw new ApiError(detailMessage(error), response.status);
  }
  return data as T;
}

/** Same as `call`, but a 404 means "nothing yet" and returns null. */
export async function callOrNull<T>(
  promise: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T | null> {
  try {
    return await call(promise);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}
