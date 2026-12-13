import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { PROVIDERS, VISION_MODELS, MODEL_CATALOG, pipelineModels, supportedEfforts } =
  await vite.ssrLoadModule("/src/lib/catalog.ts") as
    typeof import("../src/lib/catalog.ts");
await vite.close();

test("OpenAI-compatible model pickers retain older nano selections", () => {
  const direct = PROVIDERS.find((provider) => provider.id === "openai");
  const custom = PROVIDERS.find((provider) => provider.id === "custom_openai");
  const openrouter = PROVIDERS.find((provider) => provider.id === "openrouter");

  assert.ok(direct?.models.includes("gpt-5.4-nano"));
  assert.ok(custom?.models.includes("gpt-5.5"));
  assert.ok(custom?.models.includes("gpt-5.4-nano"));
  assert.ok(openrouter?.models.includes("openai/gpt-5.4-nano"));
  assert.ok(VISION_MODELS.includes("gpt-5.4-nano"));
  assert.ok(VISION_MODELS.includes("openai/gpt-5.4-nano"));
});

test("Default model IDs are selectable for their intended roles and efforts are provider-specific", () => {
  const { defaults, harnesses } = MODEL_CATALOG;
  assert.ok(pipelineModels("text").some(({ id }) => id === defaults.helper));
  assert.ok(VISION_MODELS.includes(defaults.helper));
  assert.ok(pipelineModels("image").some(({ id }) => id === defaults.image));
  assert.ok(!VISION_MODELS.includes(defaults.image));
  assert.ok(harnesses.codex.some(({ id }) => id === defaults.openresearch));
  assert.ok(supportedEfforts(harnesses.codex, "gpt-6.3-astra").includes("xhigh"));
  assert.ok(supportedEfforts(pipelineModels("vision", "gemini"), "gemini-4-neon").includes("xhigh"));
  assert.ok(!supportedEfforts(harnesses.agy, "gemini-4-neon").includes("xhigh"));
  assert.deepEqual(supportedEfforts(harnesses.codex, "custom/private-model"), []);
});
