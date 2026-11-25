export type Assurance = "established_by_rule" | "critic_supported" | "unverified" | "rejected";
export type Category = "defect" | "question" | "recommendation";
export type Severity = "critical" | "major" | "minor" | "info";
export type RunMode = "LIVE" | "MOCK" | "REPLAY";
export type Verdict = "READY" | "READY_WITH_CONDITIONS" | "NOT_READY" | "INCOMPLETE_ANALYSIS";

export interface ApiErrorBody { code: string; message: string; hint?: string | null }

export interface Mode { id: "live" | "dry_run"; title: string; run_mode: RunMode; available: boolean; reason: string | null }
export interface StatusInfo {
  app: string; version: string; git_commit: string | null; git_dirty: boolean | null;
  live: { enabled: boolean; allowed_by_server: boolean; key_configured: boolean; reason: string | null };
  model: string; fallback_models: string[];
  limits: { max_requests: number; max_total_tokens: number; max_output_tokens: number; review_batch_size: number; max_upload_bytes: number; semantics: string };
  modes: Mode[]; data_notice: string;
  quota: { probed: boolean; note: string; next_reset: { utc: string; almaty: string; rule: string };
    recorded_events: { run: string; started_at: string; stage: string; model: string; error: string }[] };
  active_job: Job | null; runs: number;
}

export interface Counts {
  requirements: number; defects: number; established: number; critic_supported: number; unverified: number;
  confirmed: number; questions: number; recommendations: number; rejected: number; critical: number; major: number; minor: number;
}
export interface UsageCard {
  attempts: number; failed_attempts: number; tokens: number; usage_complete: boolean; replayed_calls: number;
  mock_calls: number; resumed_calls: number; max_requests: number; max_total_tokens: number; token_overrun: number;
  budget_exhausted: boolean; cancelled: string | null;
}
export interface RunCard {
  id: string; kind: string; source: string; error: string | null;
  title?: string; document_name?: string; document_format?: string; document_sha256?: string;
  mode?: RunMode; provider?: string; model?: string; model_versions?: string[]; agent_version?: string;
  git_commit?: string | null; git_dirty?: boolean | null; started_at?: string; duration_s?: number | null; status?: string;
  verdict?: Verdict | null; recorded_verdict?: Verdict | null; counts?: Counts; usage?: UsageCard | null;
  incomplete_reasons?: string[];
  provenance?: string; recorded_reasons?: string[] | null;
}

export interface SourceSpan {
  block_id: string; quote: string; location: string; line_start: number | null; line_end: number | null;
  page: number | null; section_path: string[];
}
export interface Block {
  id: string; kind: string; text: string; line_start: number | null; line_end: number | null; page: number | null;
  page_end: number | null; section_id: string | null; section_path: string[]; level: number | null; marker: string | null;
}
export interface Requirement {
  id: string; original_id: string | null; kind: string; statement: string; block_ids: string[]; spans: SourceSpan[];
  original_id_verified: boolean;
}
export interface Evidence { block_id: string; claimed_quote: string; verified: boolean; span: SourceSpan | null; reason: string | null }
export interface OwnerQuestion { question: string; why_it_matters: string | null; options: string[]; acceptance_scenario: string | null }
export interface SemanticCheck { verdict: string; method: string; reasoning: string | null; duplicate_of: string | null; counter_evidence?: Evidence[] }
export interface Finding {
  id: string; candidate_id: string; scope: string; criterion: string; type: string; severity: Severity; title: string;
  explanation: string; impact: string | null; suggestion: string | null; requirement_ids: string[]; evidence: Evidence[];
  inspected_scope: string | null; owner_question: OwnerQuestion | null; confidence: number | null; origin: string;
  verification: string; verification_notes: string[]; duplicate: boolean; category: Category; semantic: SemanticCheck | null;
  severity_basis: string | null; rule_id: string | null; found_by: string | null; assurance: Assurance;
}
export interface Assessment { criterion: string; status: "PASS" | "FAIL" | "UNCERTAIN" | "NOT_APPLICABLE"; note: string | null; finding_ids: string[] }
export interface Review { requirement_id: string; assessments: Assessment[]; reviewed: boolean }
export interface PassRec {
  id: string; title: string; method: string; status: string; reason: string | null; stage: string | null;
  unit_name: string | null; units_total: number | null; units_checked: number | null; candidates: number; notes: string[];
}
export interface LlmCall {
  stage: string; model: string; attempts: number; duration_s: number; source: string; failed_attempts: number;
  prompt_tokens: number | null; output_tokens: number | null; thinking_tokens: number | null; total_tokens: number | null;
  failed: boolean; error: string | null; resumed: boolean; repaired: boolean;
}
export interface Usage {
  fresh_attempts: number; fresh_failed_attempts: number; fresh_successful_calls: number; fresh_total_tokens: number;
  fresh_usage_complete: boolean; max_requests: number; max_total_tokens: number; output_allowance: number;
  token_overrun: number; cancelled: string | null; budget_exhausted: boolean; replayed_calls: number; mock_calls: number;
  resumed_calls: number; fallback_events: string[]; by_stage?: StageUsage[];
}
export interface StageUsage { stage_group: string; calls: number; attempts: number; failed_attempts: number; duration_s: number; total_tokens: number | null }
export interface Passport {
  run_id: string; started_at: string; finished_at: string | null; duration_s: number | null; document_name: string;
  document_title: string | null; document_sha256: string; document_format: string; agent_version: string;
  git_commit: string | null; git_dirty: boolean | null; engine_fingerprint?: string | null; mode: RunMode; provider: string; model: string;
  model_versions: string[]; rubric_version: string; status: string; incomplete_reasons: string[]; resumed_calls: number;
  usage: Usage | null;
}
export interface RunData {
  passport: Passport;
  document: { name: string; format: string; sha256: string; size_bytes: number; pages: number | null; line_count: number | null; blocks: Block[]; warnings: string[] };
  requirements: Requirement[]; reviews: Review[]; set_assessments: Assessment[];
  findings: Finding[]; rejected_findings: Finding[]; passes: PassRec[]; llm_calls: LlmCall[];
  summary: Record<string, unknown>;
  readiness: { verdict: Verdict; reasons: string[]; fix_first: string[] } | null;
}
export interface RunDetail { meta: RunCard; run: RunData }

export interface GraphNode {
  id: string; original_id: string | null; kind: string; statement: string; section: string | null; location: string | null;
  defects: number; confirmed: number; questions: number; worst_severity: Severity | null;
}
export interface GraphEdge {
  source: string; target: string; kind: string; status: "established" | "candidate" | "rejected" | "relation";
  finding_id?: string; finding_type?: string; category?: string; severity?: Severity; assurance?: Assurance; title?: string;
  conflict?: boolean; score?: number; reasons?: string[]; explicit_reference?: boolean;
  /** Only for kind "group": every requirement the item names (three or more). */
  members?: string[];
}
export interface GraphData {
  nodes: GraphNode[]; edges: GraphEdge[]; groups?: GraphEdge[]; relations: GraphEdge[]; legend: Record<string, string>;
}

export interface JobEvent { t: number; stage: string | null; message: string }
export interface Job {
  id: string; mode: string; document_name: string; status: "queued" | "running" | "done" | "failed" | "cancelled";
  created_at: string; finished_at: string | null; stage: string | null; stages: { key: string; title: string }[];
  events: JobEvent[]; run_id: string | null; entry_id: string | null; verdict: Verdict | null; error: ApiErrorBody | null;
  cancel_requested: boolean;
}
export interface UploadInfo {
  upload_id: string; name: string; format: string; size_bytes: number; sha256: string; pages: number | null;
  lines: number | null; blocks: number; sections: number; warnings: string[]; extraction_complete: boolean;
  estimate: { requests_low: number; requests_high: number; normative_blocks: number; max_requests: number; max_total_tokens: number; note: string };
}

export interface Score {
  precision?: number | null; recall?: number | null; f1?: number | null; tp?: number | null; fp?: number | null; fn?: number | null;
  fp_duplicates?: number | null; fp_other?: number | null; precision_without_duplicates?: number | null;
  recall_by_location?: number | null; documents?: number | null;
}
export interface SystemScores { strict?: Score; lenient?: Score }
export interface BenchRun {
  id: string; split?: string | null; system_pairs?: number | null; model?: string | null; started_at?: string | null;
  status?: string | null; documents_total?: number | null; documents_completed?: number | null;
  documents_incomplete?: number | null; attempts?: number | null; tokens?: number | null; latency_s?: number | null;
  scores?: null | { pipeline?: SystemScores; baseline?: SystemScores };
  notes?: string[]; systems?: string[]; stopped?: string | null;
  mode?: RunMode | null; git_commit?: string | null; git_dirty?: boolean | null;
  excluded?: { document: string; reasons: string[] }[];
}
export interface Benchmark {
  status: string; message?: string; generated_at?: string | null;
  protocol?: { frozen?: boolean | null; labels_digest_ok?: boolean | null; description?: string | null; strict_rule?: string | null; lenient_rule?: string | null };
  dataset?: { dev_documents?: number | null; heldout_documents?: number | null; labels_total?: number | null; labels_by_type?: Record<string, number> };
  runs?: BenchRun[]; audit?: { procedure?: string[]; status?: string | null };
}
