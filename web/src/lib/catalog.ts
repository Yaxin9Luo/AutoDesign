import catalog from "../../../autodesign/model_catalog.json" with { type: "json" };
import type { CodingHarness, HarnessConfig, PipelineModelConfig, ProviderId } from "./api_settings";

export interface ModelSpec {
  id: string;
  efforts: string[];
  legacy?: boolean;
  vision?: boolean;
  image?: boolean;
}

export const MODEL_CATALOG: {
  providers: Record<ProviderId, ModelSpec[]>;
  harnesses: Record<string, ModelSpec[]>;
  defaults: { designer: string; helper: string; image: string; openresearch: string };
} = catalog;

export interface ProviderSpec {
  id: ProviderId;
  /** Display label. */
  name: string;
  /** One-line description shown under the name in Settings. */
  blurb: string;
  /** Where to grab a key. Surfaced as a small "Get key →" link. */
  docs_url: string;
  /** Used by the masked-input placeholder. */
  key_placeholder: string;
  /** Custom-OpenAI providers also need a base URL. */
  needs_base_url?: boolean;
  base_url_placeholder?: string;
  models: string[];
}

const metadata: Omit<ProviderSpec, "models">[] = [
  {
    id: "openrouter",
    name: "OpenRouter",
    blurb: "Single key, hundreds of models. Recommended starting point.",
    docs_url: "https://openrouter.ai/keys",
    key_placeholder: "sk-or-v1-…",
  },
  {
    id: "anthropic",
    name: "Anthropic (Direct)",
    blurb: "First-party Claude API. Direct billing with Anthropic.",
    docs_url: "https://console.anthropic.com/settings/keys",
    key_placeholder: "sk-ant-…",
  },
  {
    id: "openai",
    name: "OpenAI (Direct)",
    blurb: "First-party OpenAI API for text, vision and image generation.",
    docs_url: "https://platform.openai.com/api-keys",
    key_placeholder: "sk-proj-…",
  },
  {
    id: "gemini",
    name: "Google Gemini (Direct)",
    blurb: "First-party Gemini API for text, vision and image generation.",
    docs_url: "https://aistudio.google.com/apikey",
    key_placeholder: "AIza…",
  },
  {
    id: "custom_openai",
    name: "Custom OpenAI-compatible",
    blurb: "Anything that speaks /v1/chat/completions — Together, "
         + "Fireworks, Moonshot direct, vLLM, llama.cpp, …",
    docs_url: "",
    key_placeholder: "your-api-key",
    needs_base_url: true,
    base_url_placeholder: "https://api.together.xyz/v1",
  },
];

export const PROVIDERS: readonly ProviderSpec[] = metadata.map((provider) => ({
  ...provider,
  models: MODEL_CATALOG.providers[provider.id].map((model) => model.id),
}));

// Native provider metadata takes precedence over compatible mirrors.
const byId = new Map<string, ModelSpec>();
for (const { id } of PROVIDERS) {
  for (const model of MODEL_CATALOG.providers[id]) {
    if (!byId.has(model.id)) byId.set(model.id, model);
  }
}
const allModels = [...byId.values()];

export function pipelineModels(role: "text" | "vision" | "image", provider?: ProviderId): ModelSpec[] {
  const models = provider ? MODEL_CATALOG.providers[provider] ?? [] : allModels;
  return models.filter((model) => (
    role === "image" ? model.image : !model.image && (role === "text" || model.vision)
  ));
}

export const VISION_MODELS = pipelineModels("vision").map((model) => model.id);

export function supportedEfforts(models: ModelSpec[], selected?: string): string[] {
  return models.find(({ id }) => id === selected?.trim())?.efforts ?? [];
}

export function invalidEffort(efforts: string[], effort?: string): boolean {
  return !!effort && !efforts.includes(effort);
}

export function codingSelection(cfg: HarnessConfig, fallback: CodingHarness = "codex") {
  const harness = cfg.code_editor ?? cfg.designer_author ?? fallback;
  const model = cfg.code_editor_model ?? cfg.designer_author_model ?? "";
  const models = MODEL_CATALOG.harnesses[harness] ?? [];
  // Older profiles may use separate author and editor models. One coding
  // effort is shared across both commands, so it must be valid for both.
  const author = cfg.designer_author ?? harness;
  const authorModel = cfg.designer_author_model ?? model;
  const separate = harness !== author || model !== authorModel;
  let efforts = supportedEfforts(models, model);
  if (separate) {
    const authorEfforts = supportedEfforts(MODEL_CATALOG.harnesses[author] ?? [], authorModel);
    efforts = efforts.filter((effort) => authorEfforts.includes(effort));
  }
  return { harness, model, models, efforts, separate, invalid: invalidEffort(efforts, cfg.reasoning_effort) };
}

export function invalidHelperSettings(config: PipelineModelConfig, customEnabled: boolean): boolean {
  return (["text", "vision"] as const).some((role) => {
    const provider = config[`${role}_provider`];
    if (provider && !config[role]?.trim()) return true;
    if (provider === "custom_openai" && !customEnabled) return true;
    const models = pipelineModels(role, provider);
    return invalidEffort(supportedEfforts(models, config[role]), config[`${role}_reasoning_effort`]);
  });
}
