/**
 * Unified per-browser API config: provider keys + base URLs + per-agent
 * model picks. Stored under `autodesign.config.v2`. Migrates legacy
 * `designanything.config.v2` and `designanything.api_keys.v1` values on read.
 *
 * Sole owner of the wire-format that maps to the FastAPI shim's
 * `_HEADER_TO_ENV` table — see scripts/web_server.py. Adding a new
 * provider or agent is two lines (catalog.ts entry + a header below).
 */

import { codingSelection } from "./catalog.ts";

const STORAGE_KEY = "autodesign.config.v2";
const LEGACY_STORAGE_KEY = "designanything.config.v2";
const LEGACY_V1_KEY = "designanything.api_keys.v1";
const DEMO_USER_KEY = "autodesign.demo_user.v1";
const LEGACY_DEMO_USER_KEY = "designanything.demo_user.v1";
const DEMO_MODE_KEY = "autodesign.demo_mode.v1";
const LEGACY_DEMO_MODE_KEY = "designanything.demo_mode.v1";
let publicUserIsolation = false;

export type ProviderId =
  | "openrouter"
  | "anthropic"
  | "openai"
  | "gemini"
  | "custom_openai";

export type AgentId =
  | "designer"
  | "enhancer"
  | "claim_graph"
  | "deck_outline"
  | "paper_memory"
  | "ingest"
  | "critic"
  | "composer"
  | "image"
  | "image_fallback";

export type CodingHarness =
  | "codex"
  | "claude"
  | "deepseek"
  | "agy"
  | "opencode"
  | "kimi"
  | "mimo"
  | "pi"
  | "zcode";

/** Per-agent model pick. `provider === undefined` (or `"auto"` from the
 *  UI) means "let the backend route based on which keys are
 *  configured" — equivalent to NOT sending an X-Provider-* header. */
export interface AgentChoice {
  provider?: ProviderId;
  /** Free-text — most providers expose hundreds of models; the catalog
   *  surfaces a curated few but power users paste exotic ids verbatim. */
  model?: string;
}

export interface OpenResearchConfig {
  model?: string;
  enabled?: boolean;
  org_id?: string;
  repo_full_name?: string;
  token?: string;
  submitter_timeout_s?: string;
}

export interface HarnessConfig {
  reasoning_effort?: string;
  designer_author?: CodingHarness;
  designer_author_model?: string;
  code_editor?: CodingHarness;
  code_editor_model?: string;
  /** Optional explicit API key for the harness CLI subprocess (claude →
   *  ANTHROPIC_API_KEY, codex → OPENAI_API_KEY, deepseek → DEEPSEEK_API_KEY).
   *  Distinct from the pipeline provider keys — only authenticates the
   *  coding-agent CLI. */
  harness_api_key?: string;
}

/** Coarse per-group model overrides for helper pipeline roles. One value each
 *  covers many agents, so users don't fill a model per agent. Empty text /
 *  vision use the backend defaults and never inherit the coding-agent model. */
export interface PipelineModelConfig {
  /** Text roles: enhancer/claim_graph/deck_outline/paper_memory/composer. */
  text?: string;
  text_provider?: ProviderId;
  text_reasoning_effort?: string;
  /** Vision roles: ingest + critic. */
  vision?: string;
  vision_provider?: ProviderId;
  vision_reasoning_effort?: string;
  /** Image generation. */
  image?: string;
}

export interface ApiConfig {
  /** Per-provider credentials. */
  keys: Partial<Record<ProviderId, string>>;
  /** Optional base URLs. Only relevant for `custom_openai` (always
   *  needed) and the rare Anthropic-via-proxy case. */
  bases: {
    custom_openai?: string;
    anthropic?: string;
  };
  /** Per-agent { provider, model }. Empty entries fall back to the
   *  backend's default for that role. */
  models: Partial<Record<AgentId, AgentChoice>>;
  /** Coarse text / vision / image model overrides for the pipeline. */
  pipeline_models: PipelineModelConfig;
  /** Browser-local coding harness picks for HTML authoring and revisions. */
  harnesses: HarnessConfig;
  /** Browser-local OpenResearch GUI submitter config. */
  openresearch: OpenResearchConfig;
}

interface PersistedShape {
  v: 2;
  config: ApiConfig;
}

const empty = (): ApiConfig => ({
  keys: {},
  bases: {},
  models: {},
  pipeline_models: {},
  harnesses: {},
  openresearch: {},
});

export function readConfig(): ApiConfig {
  const current = readV2Config(STORAGE_KEY);
  if (current) return current;

  const legacyV2 = readV2Config(LEGACY_STORAGE_KEY);
  if (legacyV2) {
    try {
      saveConfig(legacyV2);
      window.localStorage.removeItem(LEGACY_STORAGE_KEY);
    } catch {
      // Keep reading the legacy value if quota blocks migration.
    }
    return legacyV2;
  }

  // Migrate v1 — only had OpenRouter + Gemini keys.
  try {
    const legacy = window.localStorage.getItem(LEGACY_V1_KEY);
    if (legacy) {
      const parsed = JSON.parse(legacy) as {
        v?: number;
        keys?: { openrouter?: string; gemini?: string };
      };
      if (parsed?.v === 1 && parsed.keys) {
        const next: ApiConfig = empty();
        if (parsed.keys.openrouter) next.keys.openrouter = parsed.keys.openrouter;
        if (parsed.keys.gemini) next.keys.gemini = parsed.keys.gemini;
        // Persist under the v2 key so the next read is a hot path.
        try {
          saveConfig(next);
          window.localStorage.removeItem(LEGACY_V1_KEY);
        } catch {
          // Keep reading the legacy value if quota blocks migration.
        }
        return next;
      }
    }
  } catch {
    // fall through to empty
  }
  return empty();
}

function readV2Config(key: string): ApiConfig | null {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as PersistedShape;
    if (parsed?.v === 2 && parsed.config) return normalizeConfig(parsed.config);
  } catch {
    // Ignore malformed browser-local settings and continue through fallbacks.
  }
  return null;
}

export function saveConfig(next: ApiConfig): void {
  // Strip empty strings so we don't pollute headers with blanks.
  const cleaned: ApiConfig = {
    keys: prune(next.keys),
    bases: prune(next.bases),
    models: {},
    pipeline_models: prunePipelineModels(next.pipeline_models ?? {}),
    harnesses: pruneHarnesses(next.harnesses ?? {}),
    openresearch: pruneOpenResearch(next.openresearch ?? {}),
  };
  for (const [k, v] of Object.entries(next.models)) {
    if (!isAgentId(k)) continue;
    if (!v) continue;
    const provider = v.provider && v.provider !== ("auto" as ProviderId)
      ? v.provider : undefined;
    const model = v.model?.trim() || undefined;
    if (!provider && !model) continue;
    cleaned.models[k as AgentId] = {
      ...(provider ? { provider } : {}),
      ...(model ? { model } : {}),
    };
  }
  const payload: PersistedShape = { v: 2, config: cleaned };
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(payload));
}

export function clearConfig(): void {
  window.localStorage.removeItem(STORAGE_KEY);
  window.localStorage.removeItem(LEGACY_STORAGE_KEY);
  window.localStorage.removeItem(LEGACY_V1_KEY);
}

function prune<T extends Record<string, string | undefined>>(
  obj: T
): T {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(obj)) {
    if (v && v.trim()) out[k] = v.trim();
  }
  return out as T;
}

function normalizeConfig(raw: Partial<ApiConfig>): ApiConfig {
  const incoming = raw.models as (Partial<Record<AgentId | "planner" | string, AgentChoice>> | undefined);
  const models: Partial<Record<AgentId, AgentChoice>> = {};
  for (const [k, v] of Object.entries(incoming ?? {})) {
    if (isAgentId(k)) models[k] = v;
  }
  if (!models.designer && incoming?.planner) {
    models.designer = incoming.planner;
  }
  return {
    keys: raw.keys ?? {},
    bases: raw.bases ?? {},
    models,
    pipeline_models: prunePipelineModels(raw.pipeline_models ?? {}),
    harnesses: pruneHarnesses(raw.harnesses ?? {}),
    openresearch: pruneOpenResearch(raw.openresearch ?? {}),
  };
}

function explicitEffort(value?: string): string | undefined {
  const effort = value?.trim();
  return effort && effort !== "auto" ? effort : undefined;
}

function prunePipelineModels(raw: Partial<PipelineModelConfig>): PipelineModelConfig {
  const out: PipelineModelConfig = {};
  if (raw.text?.trim()) out.text = raw.text.trim();
  if (raw.vision?.trim()) out.vision = raw.vision.trim();
  if (raw.image?.trim()) out.image = raw.image.trim();
  for (const role of ["text", "vision"] as const) {
    const provider = raw[`${role}_provider`];
    const effort = explicitEffort(raw[`${role}_reasoning_effort`]);
    if (provider) out[`${role}_provider`] = provider;
    if (effort) out[`${role}_reasoning_effort`] = effort;
  }
  return out;
}

const CODING_HARNESSES = new Set<CodingHarness>([
  "codex",
  "claude",
  "deepseek",
  "agy",
  "opencode",
  "kimi",
  "mimo",
  "pi",
  "zcode",
]);

function pruneHarnesses(raw: Partial<HarnessConfig>): HarnessConfig {
  const out: HarnessConfig = {};
  const effort = explicitEffort(raw.reasoning_effort);
  if (effort) out.reasoning_effort = effort;
  if (raw.designer_author && CODING_HARNESSES.has(raw.designer_author)) {
    out.designer_author = raw.designer_author;
  }
  if (raw.designer_author_model?.trim()) {
    out.designer_author_model = raw.designer_author_model.trim();
  }
  if (raw.code_editor && CODING_HARNESSES.has(raw.code_editor)) {
    out.code_editor = raw.code_editor;
  }
  if (raw.code_editor_model?.trim()) {
    out.code_editor_model = raw.code_editor_model.trim();
  }
  if (raw.harness_api_key?.trim()) {
    out.harness_api_key = raw.harness_api_key.trim();
  }
  return out;
}

function pruneOpenResearch(raw: OpenResearchConfig): OpenResearchConfig {
  const out: OpenResearchConfig = {};
  if (raw.model?.trim()) out.model = raw.model.trim();
  if (raw.enabled !== undefined) out.enabled = !!raw.enabled;
  const org_id = raw.org_id?.trim();
  const repo_full_name = raw.repo_full_name?.trim();
  const token = raw.token?.trim();
  const submitter_timeout_s = raw.submitter_timeout_s?.trim();
  if (org_id) out.org_id = org_id;
  if (repo_full_name) out.repo_full_name = repo_full_name;
  if (token) out.token = token;
  if (submitter_timeout_s) out.submitter_timeout_s = submitter_timeout_s;
  return out;
}

/** Convert config to the HTTP headers the FastAPI shim consumes. */
export function configHeaders(cfg: ApiConfig): Record<string, string> {
  const h: Record<string, string> = {};
  if (cfg.keys.openrouter) h["X-OpenRouter-Key"] = cfg.keys.openrouter;
  if (cfg.keys.anthropic) h["X-Anthropic-Key"] = cfg.keys.anthropic;
  if (cfg.keys.openai) h["X-OpenAI-Key"] = cfg.keys.openai;
  if (cfg.keys.gemini) h["X-Gemini-Key"] = cfg.keys.gemini;
  if (!publicUserIsolation && cfg.keys.custom_openai?.trim() && cfg.bases.custom_openai?.trim()) {
    h["X-Custom-OpenAI-Key"] = cfg.keys.custom_openai.trim();
    h["X-Custom-OpenAI-Base"] = cfg.bases.custom_openai.trim();
  }
  if (!publicUserIsolation && cfg.keys.anthropic?.trim() && cfg.bases.anthropic?.trim()) {
    h["X-Anthropic-Base"] = cfg.bases.anthropic.trim();
  }

  const H = pruneHarnesses(cfg.harnesses ?? {});
  if (H.reasoning_effort) {
    // An older browser profile may retain an effort unsupported by today's CLI.
    if (codingSelection(H).invalid) {
      throw new Error("Unsupported coding effort. Choose a supported level in Settings.");
    }
    h["X-Coding-Reasoning-Effort"] = H.reasoning_effort;
  }
  if (H.designer_author) h["X-Designer-Author-Harness"] = H.designer_author;
  if (H.designer_author_model) h["X-Designer-Author-Model"] = H.designer_author_model;
  const harness = H.designer_author ?? H.code_editor ?? "codex";
  if (H.harness_api_key && ["codex", "claude", "deepseek"].includes(harness)) {
    h["X-Designer-Author-Key"] = H.harness_api_key;
  }
  if (H.code_editor) h["X-Code-Editor-Harness"] = H.code_editor;
  if (H.code_editor_model) h["X-Code-Editor-Model"] = H.code_editor_model;

  const O = cfg.openresearch;
  if (O.model?.trim()) h["X-OpenResearch-Model"] = O.model.trim();
  if (O.enabled === true) h["X-OpenResearch-Submitter"] = "custom";
  else if (O.enabled === false) h["X-OpenResearch-Submitter"] = "off";
  if (O.org_id) h["X-OpenResearch-Org-Id"] = O.org_id;
  if (O.repo_full_name) h["X-OpenResearch-Repo"] = O.repo_full_name;
  if (O.token) h["X-OpenResearch-Token"] = O.token;
  if (O.submitter_timeout_s) {
    h["X-OpenResearch-Submitter-Timeout"] = O.submitter_timeout_s;
  }

  const M = cfg.models;
  const designerModel = M.designer?.model?.trim();
  const enhancerModel = M.enhancer?.model?.trim();
  const claimGraphModel = M.claim_graph?.model?.trim();
  const deckOutlineModel = M.deck_outline?.model?.trim();
  const paperMemoryModel = M.paper_memory?.model?.trim();
  const ingestModel = M.ingest?.model?.trim();
  const criticModel = M.critic?.model?.trim();
  const composerModel = M.composer?.model?.trim();
  const imageModel = M.image?.model?.trim();
  const imageFallbackModel = M.image_fallback?.model?.trim();
  if (designerModel) h["X-Model-Designer"] = designerModel;
  if (enhancerModel) h["X-Model-Enhancer"] = enhancerModel;
  if (claimGraphModel) h["X-Model-Claim-Graph"] = claimGraphModel;
  if (deckOutlineModel) h["X-Model-Deck-Outline"] = deckOutlineModel;
  if (paperMemoryModel) h["X-Model-Paper-Memory"] = paperMemoryModel;
  if (ingestModel) h["X-Model-Ingest"] = ingestModel;
  if (criticModel) h["X-Model-Critic"] = criticModel;
  if (composerModel) h["X-Model-Composer"] = composerModel;
  if (imageModel) h["X-Model-Image"] = imageModel;
  if (imageFallbackModel) h["X-Model-Image-Fallback"] = imageFallbackModel;

  // Explicit group settings take precedence over older per-agent choices.
  const PM = prunePipelineModels(cfg.pipeline_models ?? {});
  const { text: textModel, vision: visionModel, image: pipelineImageModel } = PM;
  if (PM.text_provider) h["X-Text-Model-Provider"] = PM.text_provider;
  if (PM.vision_provider) h["X-Vision-Model-Provider"] = PM.vision_provider;
  if (PM.text_reasoning_effort) h["X-Text-Reasoning-Effort"] = PM.text_reasoning_effort;
  if (PM.vision_reasoning_effort) h["X-Vision-Reasoning-Effort"] = PM.vision_reasoning_effort;
  if (textModel) {
    h["X-Model-Enhancer"] = textModel;
    h["X-Model-Claim-Graph"] = textModel;
    h["X-Model-Deck-Outline"] = textModel;
    h["X-Model-Paper-Memory"] = textModel;
    h["X-Model-Composer"] = textModel;
  }
  if (visionModel) {
    h["X-Model-Ingest"] = visionModel;
    h["X-Model-Critic"] = visionModel;
  }
  if (pipelineImageModel) h["X-Model-Image"] = pipelineImageModel;

  // Preserve per-agent routing in older profiles, including native vs
  // compatible endpoints, unless a group setting overrides that agent.
  for (const [agent, pick] of Object.entries(M)) {
    if (!isAgentId(agent) || !pick?.provider || pick.provider === ("auto" as ProviderId)) continue;
    if (agent === "image" || agent === "image_fallback") continue;
    const vision = agent === "ingest" || agent === "critic";
    if (vision && (visionModel || PM.vision_provider)) continue;
    if (!vision && agent !== "designer" && (textModel || PM.text_provider)) continue;
    h[`X-Provider-${capAgent(agent)}`] = pick.provider;
  }
  return h;
}

function demoUserId(): string {
  const existing = readMigratedValue(DEMO_USER_KEY, LEGACY_DEMO_USER_KEY);
  if (existing) return existing;
  const generated = typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `demo_${Date.now().toString(36)}_${Math.random().toString(36).slice(2)}`;
  window.localStorage.setItem(DEMO_USER_KEY, generated);
  return generated;
}

export function currentDemoUserScope(): string {
  return demoUserId();
}

function demoHeaders(): Record<string, string> {
  const id = demoUserId();
  document.cookie = [
    `autodesign_demo_user=${encodeURIComponent(id)}`,
    "Path=/",
    "SameSite=Lax",
    "Max-Age=31536000",
  ].join("; ");
  return { "X-Demo-User": id };
}

export function setServerMode(enabled: boolean, hosted: boolean): void {
  publicUserIsolation = hosted;
  window.localStorage.setItem(DEMO_MODE_KEY, enabled ? "1" : "0");
  window.localStorage.removeItem(LEGACY_DEMO_MODE_KEY);
}

function isDemoMode(): boolean {
  return readMigratedValue(DEMO_MODE_KEY, LEGACY_DEMO_MODE_KEY) === "1";
}

function readMigratedValue(key: string, legacyKey: string): string | null {
  const current = window.localStorage.getItem(key);
  if (current !== null) return current;
  const legacy = window.localStorage.getItem(legacyKey);
  if (legacy === null) return null;
  try {
    window.localStorage.setItem(key, legacy);
    window.localStorage.removeItem(legacyKey);
  } catch {
    // Return the legacy value if quota blocks migration.
  }
  return legacy;
}

function isAgentId(value: string): value is AgentId {
  return value === "designer"
    || value === "enhancer"
    || value === "claim_graph"
    || value === "deck_outline"
    || value === "paper_memory"
    || value === "ingest"
    || value === "critic"
    || value === "composer"
    || value === "image"
    || value === "image_fallback";
}

function capAgent(a: AgentId): string {
  const map: Record<AgentId, string> = {
    designer: "Designer",
    enhancer: "Enhancer",
    claim_graph: "Claim-Graph",
    deck_outline: "Deck-Outline",
    paper_memory: "Paper-Memory",
    ingest: "Ingest",
    critic: "Critic",
    composer: "Composer",
    image: "Image",
    image_fallback: "Image-Fallback",
  };
  return map[a];
}

/** "sk-or-v1-1234abcd5678..." → "sk-or-v1-1234…cd5678" for display. */
export function maskKey(key: string | undefined): string {
  if (!key) return "";
  if (key.length <= 12) return "••••";
  return `${key.slice(0, 8)}…${key.slice(-6)}`;
}

// ---------- Legacy named exports (Pass 7 callers) -----------------------------

/** @deprecated Use `readConfig().keys`. Kept so the empty-hero footer
 *  doesn't have to import the larger `readConfig`. */
export function readKeys(): { openrouter?: string; gemini?: string } {
  const c = readConfig();
  return { openrouter: c.keys.openrouter, gemini: c.keys.gemini };
}

/** Headers shim — what the old `keys.ts` exported. Kept as the single
 *  pass-through point for `api.ts`. */
export function keyHeaders(cfg?: ApiConfig): Record<string, string> {
  if (isDemoMode()) return demoHeaders();
  return { ...configHeaders(cfg ?? readConfig()), ...demoHeaders() };
}

/** Model discovery uses only the selected provider's unsaved configuration. */
export function modelDiscoveryHeaders(provider: ProviderId, cfg: ApiConfig): Record<string, string> {
  if (isDemoMode()) return demoHeaders();
  const scoped = empty();
  scoped.keys[provider] = cfg.keys[provider]?.trim();
  if (provider === "custom_openai" || provider === "anthropic") {
    scoped.bases[provider] = cfg.bases[provider]?.trim();
  }
  return keyHeaders(scoped);
}
