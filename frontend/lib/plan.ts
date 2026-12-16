/**
 * Shape of the integration plan JSON (backend: app/planning/schemas.py). The API returns it
 * as an untyped object, so it is described here by hand; keep the two in step.
 */
export type Basis = "documented" | "inferred";

export interface ParamBinding {
  name: string;
  source: "config" | "previous_step" | "constant";
  config_key: string | null;
  from_step: string | null;
  from_field: string | null;
  value: string | null;
  basis: Basis;
  assumption_id: string | null;
  reason: string;
}

export interface PlanStep {
  step_id: string;
  endpoint_id: string;
  purpose: string;
  params: ParamBinding[];
  collect_all_pages: boolean;
}

export interface OutputField {
  name: string;
  from_step: string;
  source_field: string;
  description: string;
  basis: Basis;
  assumption_id: string | null;
}

export interface CategoryPlan {
  category: string;
  supported: boolean;
  interpretation: string;
  basis: Basis;
  assumption_id: string | null;
  steps: PlanStep[];
  output_fields: OutputField[];
  limitations: string[];
}

export interface Assumption {
  id: string;
  statement: string;
  why_needed: string;
  risk: string;
}

export interface ConfigKey {
  name: string;
  description: string;
  secret: boolean;
  required: boolean;
}

export interface IntegrationPlan {
  summary: string;
  base_url: string;
  auth_scheme: string;
  auth_config_keys: string[];
  auth_reason: string;
  categories: CategoryPlan[];
  assumptions: Assumption[];
  config_keys: ConfigKey[];
  documentation_gaps: string[];
  warnings: string[];
}
