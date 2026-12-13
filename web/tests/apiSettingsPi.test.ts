import assert from "node:assert/strict";
import test from "node:test";

class MemoryStorage implements Storage {
  private readonly values = new Map<string, string>();

  get length() { return this.values.size; }
  clear() { this.values.clear(); }
  getItem(key: string) { return this.values.get(key) ?? null; }
  key(index: number) { return [...this.values.keys()][index] ?? null; }
  removeItem(key: string) { this.values.delete(key); }
  setItem(key: string, value: string) { this.values.set(key, value); }
}

const localStorage = new MemoryStorage();
Object.assign(globalThis, { window: globalThis, localStorage });

const { configHeaders, readConfig, saveConfig } = await import("../src/lib/api_settings.ts");

test("Pi settings preserve the harness and optional provider/model selection", () => {
  localStorage.clear();
  saveConfig({
    keys: {},
    bases: {},
    models: {},
    pipeline_models: {},
    harnesses: {
      designer_author: "pi",
      designer_author_model: "   ",
      code_editor: "pi",
      code_editor_model: "   ",
    },
    openresearch: {},
  });

  const restored = readConfig();
  assert.deepEqual(restored.harnesses, {
    designer_author: "pi",
    code_editor: "pi",
  });
  assert.deepEqual(configHeaders(restored), {
    "X-Designer-Author-Harness": "pi",
    "X-Code-Editor-Harness": "pi",
  });

  localStorage.clear();
  saveConfig({
    keys: {},
    bases: {},
    models: {},
    pipeline_models: {},
    harnesses: {
      designer_author: "pi",
      designer_author_model: " openai/gpt-5.5 ",
      code_editor: "pi",
      code_editor_model: " openai/gpt-5.5 ",
    },
    openresearch: {},
  });

  const restoredWithModel = readConfig();
  assert.equal(restoredWithModel.harnesses.designer_author_model, "openai/gpt-5.5");
  assert.equal(restoredWithModel.harnesses.code_editor_model, "openai/gpt-5.5");
});

test("Coding-harness models stay isolated from pipeline helper models", () => {
  const configuredHarness = configHeaders({
    keys: { openai: "test-openai-key" },
    bases: {},
    models: {},
    pipeline_models: {},
    harnesses: {
      designer_author: "codex",
      designer_author_model: "gpt-5.5",
    },
    openresearch: {},
  });
  assert.equal(configuredHarness["X-Designer-Author-Model"], "gpt-5.5");
  assert.equal(configuredHarness["X-Model-Designer"], undefined);
  assert.equal(configuredHarness["X-Model-Enhancer"], undefined);
  assert.equal(configuredHarness["X-Model-Ingest"], undefined);

  const blankPipeline = configHeaders({
    keys: { openai: "test-openai-key" },
    bases: {},
    models: {},
    pipeline_models: { text: "   ", vision: "" },
    harnesses: {
      designer_author: "codex",
      designer_author_model: "gpt-5.5",
    },
    openresearch: {},
  });
  assert.equal(blankPipeline["X-Model-Designer"], undefined);
  assert.equal(blankPipeline["X-Model-Enhancer"], undefined);
  assert.equal(blankPipeline["X-Model-Ingest"], undefined);

  const harnessDefault = configHeaders({
    keys: { openai: "test-openai-key" },
    bases: {},
    models: {},
    pipeline_models: {},
    harnesses: { designer_author: "codex" },
    openresearch: {},
  });
  assert.equal(harnessDefault["X-Model-Designer"], undefined);
});

test("Explicit pipeline models configure helper roles without overriding Designer", () => {
  const headers = configHeaders({
    keys: { custom_openai: "test-company-key" },
    bases: { custom_openai: "https://company.example/v1" },
    models: {},
    pipeline_models: {
      text: "helper-text-model",
      vision: "helper-vision-model",
    },
    harnesses: {
      designer_author: "codex",
      designer_author_model: "gpt-5.5",
    },
    openresearch: {},
  });

  assert.equal(headers["X-Designer-Author-Model"], "gpt-5.5");
  assert.equal(headers["X-Model-Designer"], undefined);
  for (const name of [
    "X-Model-Enhancer",
    "X-Model-Claim-Graph",
    "X-Model-Deck-Outline",
    "X-Model-Paper-Memory",
    "X-Model-Composer",
  ]) {
    assert.equal(headers[name], "helper-text-model", name);
  }
  for (const name of ["X-Model-Ingest", "X-Model-Critic"]) {
    assert.equal(headers[name], "helper-vision-model", name);
  }
});

test("OpenResearch settings send only headers the server reads", () => {
  // scripts/web_server.py _HEADER_TO_ENV maps exactly these OpenResearch headers.
  const serverRead = new Set([
    "X-OpenResearch-Submitter",
    "X-OpenResearch-Model",
    "X-OpenResearch-Org-Id",
    "X-OpenResearch-Repo",
    "X-OpenResearch-Token",
    "X-OpenResearch-Submitter-Timeout",
  ]);
  localStorage.clear();
  // Settings saved by an older build still carry the two removed fields.
  localStorage.setItem("autodesign.config.v2", JSON.stringify({
    v: 2,
    config: {
      keys: {},
      bases: {},
      models: {},
      openresearch: {
        enabled: true,
        model: "gpt-6.2-sol",
        org_id: "org",
        repo_full_name: "owner/repo",
        token: "tok",
        api_url: "https://example.invalid",
        submitter_cmd: "codex exec -",
        submitter_timeout_s: "900",
      },
    },
  }));
  const headers = configHeaders(readConfig());
  const sent = Object.keys(headers).filter((name) => name.startsWith("X-OpenResearch-"));
  assert.deepEqual(sent.filter((name) => !serverRead.has(name)), []);
  assert.equal(sent.length, serverRead.size);
  assert.equal(headers["X-OpenResearch-Model"], "gpt-6.2-sol");
});

test("Explicit coding, text and vision efforts persist separately and auto defers to the server", () => {
  localStorage.clear();
  saveConfig({
    keys: {},
    bases: {},
    models: {
      designer: { model: "legacy/designer" },
      enhancer: { model: "old", provider: "anthropic" },
      image: { model: "legacy/image" },
    },
    pipeline_models: {
      text_provider: "custom_openai",
      text: " deepseek-v4-pro ",
      text_reasoning_effort: "none",
      vision_provider: "gemini",
      vision: "gemini-4-neon",
      vision_reasoning_effort: " high ",
    },
    harnesses: { code_editor: "codex", code_editor_model: "gpt-6.3-astra", reasoning_effort: "xhigh" },
    openresearch: { model: " gpt-6.2-sol " },
  });

  const config = readConfig();
  const headers = configHeaders(config);
  assert.equal(headers["X-Coding-Reasoning-Effort"], "xhigh");
  assert.equal(headers["X-Text-Model-Provider"], "custom_openai");
  assert.equal(headers["X-Text-Reasoning-Effort"], "none");
  assert.equal(headers["X-Model-Enhancer"], "deepseek-v4-pro");
  assert.equal(headers["X-Provider-Enhancer"], undefined);
  assert.equal(headers["X-Vision-Model-Provider"], "gemini");
  assert.equal(headers["X-Vision-Reasoning-Effort"], "high");
  assert.equal(headers["X-Model-Ingest"], "gemini-4-neon");
  assert.equal(headers["X-OpenResearch-Model"], "gpt-6.2-sol");
  assert.equal(headers["X-Model-Designer"], "legacy/designer");
  assert.equal(headers["X-Model-Image"], "legacy/image");

  config.pipeline_models = { text_reasoning_effort: "auto", vision_reasoning_effort: " " };
  config.harnesses = { reasoning_effort: "auto" };
  saveConfig(config);
  const automatic = configHeaders(readConfig());
  assert.ok(!Object.keys(automatic).some((header) => header.endsWith("-Reasoning-Effort")));
  assert.equal(automatic["X-Model-Enhancer"], "old");
  assert.equal(automatic["X-Provider-Enhancer"], "anthropic");
});

test("Direct provider and custom endpoint credentials are separate and bases require paired keys", () => {
  localStorage.clear();
  const config = readConfig();
  config.keys = { openai: "mock-native" };
  config.bases = { custom_openai: "https://custom.example/v1", anthropic: "https://other.example" };
  assert.deepEqual(configHeaders(config), { "X-OpenAI-Key": "mock-native" });
  config.keys.custom_openai = "mock-custom";
  assert.deepEqual(configHeaders(config), {
    "X-OpenAI-Key": "mock-native",
    "X-Custom-OpenAI-Key": "mock-custom",
    "X-Custom-OpenAI-Base": "https://custom.example/v1",
  });
});

test("An incompatible saved effort is reported before a request can silently drop it", () => {
  localStorage.clear();
  for (const model of ["", "private-model"]) {
    assert.throws(() => configHeaders({
      ...readConfig(),
      harnesses: { code_editor: "codex", code_editor_model: model, reasoning_effort: "xhigh" },
    }), /Unsupported coding effort/);
  }
});

test("Legacy agent providers stay independent unless a group explicitly overrides that role", () => {
  localStorage.clear();
  const config = readConfig();
  config.models = {
    designer: { provider: "openai" },
    enhancer: { provider: "custom_openai" },
    deck_outline: { provider: "anthropic" },
    ingest: { provider: "gemini" },
    critic: { provider: "openrouter" },
  };
  assert.deepEqual(configHeaders(config), {
    "X-Provider-Designer": "openai",
    "X-Provider-Enhancer": "custom_openai",
    "X-Provider-Deck-Outline": "anthropic",
    "X-Provider-Ingest": "gemini",
    "X-Provider-Critic": "openrouter",
  });
  config.pipeline_models = { text: "gpt-6-luna", vision: "gemini-4-neon", vision_provider: "gemini" };
  const headers = configHeaders(config);
  assert.deepEqual(Object.keys(headers).filter((name) => name.startsWith("X-Provider-")), ["X-Provider-Designer"]);
  assert.equal(headers["X-Vision-Model-Provider"], "gemini");
});
