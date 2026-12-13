import assert from "node:assert/strict";
import test, { afterEach } from "node:test";
import { fileURLToPath } from "node:url";
import { Window } from "happy-dom";
import React, { act } from "react";
import { createServer } from "vite";
import { translate } from "../src/lib/i18n.ts";

const dom = new Window({ url: "http://localhost/" });
Object.assign(globalThis, {
  window: dom,
  document: dom.document,
  HTMLElement: dom.HTMLElement,
  Node: dom.Node,
  Event: dom.Event,
  MouseEvent: dom.MouseEvent,
  IS_REACT_ACT_ENVIRONMENT: true,
});
const { createRoot } = await import("react-dom/client");
const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { SettingsDrawer } = await vite.ssrLoadModule("/src/components/SettingsDrawer.tsx") as
  typeof import("../src/components/SettingsDrawer.tsx");
const { FailureCard } = await vite.ssrLoadModule("/src/components/FailureCard.tsx") as
  typeof import("../src/components/FailureCard.tsx");
const { useApp } = await vite.ssrLoadModule("/src/lib/store.ts") as typeof import("../src/lib/store.ts");
const { readConfig, saveConfig, configHeaders } = await vite.ssrLoadModule("/src/lib/api_settings.ts") as
  typeof import("../src/lib/api_settings.ts");
await vite.close();

const requests: Array<{ path: string; headers: Headers; signal?: AbortSignal | null }> = [];
let discovery: (path: string) => Promise<Response>;
globalThis.fetch = async (target, init) => {
  const path = String(target);
  requests.push({ path, headers: new Headers(init?.headers), signal: init?.signal });
  if (path.startsWith("/api/models?")) return discovery(path);
  if (path.startsWith("/api/harness/auth-status")) return Response.json({ available: true });
  if (path === "/api/coding-agent/smoke") return Response.json({ ok: true });
  throw new Error("Unexpected request " + path);
};

let root: ReturnType<typeof createRoot> | undefined;
async function openSettings(hosted = false) {
  useApp.setState({
    settings_open: true,
    ui_language: "en",
    loadBackendInfo: async () => {},
    closeSettings: () => {},
    backend_info: {
      designer_model: "test-designer",
      image_model: "test-image",
      models: {},
      public_user_isolation: hosted,
      backend_profile: {
        code_editor: { available: true, harness: "codex", cmd: "codex", timeout_s: 60, max_attempts: 1 },
      },
    },
  });
  root = createRoot(document.body.appendChild(document.createElement("div")));
  await act(async () => root!.render(React.createElement(SettingsDrawer)));
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  document.body.innerHTML = "";
  window.localStorage.clear();
  requests.length = 0;
});

function select(label: string) {
  const id = [...document.querySelectorAll("label")].find((item) => item.textContent === label)?.htmlFor;
  assert.ok(id, "Missing label " + label);
  const field = document.getElementById(id) as HTMLSelectElement;
  assert.ok(field, "Missing field " + label);
  return field;
}

async function choose(label: string, value: string) {
  const field = select(label);
  const option = [...field.querySelectorAll("option")].find((opt) => opt.value === value || opt.textContent === value);
  assert.ok(option, "Missing " + label + " option " + value);
  assert.equal(option.disabled, false);
  await act(async () => {
    field.value = option.value;
    field.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

function button(name: string) {
  const found = [...document.querySelectorAll("button")].find((b) => b.textContent?.includes(name));
  assert.ok(found, "Missing button " + name);
  return found;
}

async function click(name: string) {
  const target = button(name);
  assert.equal(target.disabled, false, name + " is disabled");
  await act(async () => target.click());
}

async function type(selector: string, value: string) {
  const input = document.querySelector<HTMLInputElement>(selector);
  assert.ok(input, "Missing " + selector);
  await act(async () => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), "value")?.set?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

test("Discovery is explicit, scoped to the draft provider and retains selections on failure", async () => {
  saveConfig({
    ...readConfig(),
    keys: { openai: "mock-direct", anthropic: "mock-other" },
    models: { designer: { model: "legacy-designer" } },
    openresearch: { token: "mock-token" },
  });
  await openSettings();
  await choose("Text provider", "custom_openai");
  assert.equal(button("Refresh models").disabled, true);
  await type('input[placeholder="https://api.together.xyz/v1"]', "https://custom.example/v1");
  assert.equal(button("Refresh models").disabled, true);
  await type('input[placeholder="your-api-key"]', "mock-custom");
  assert.equal(requests.length, 0);
  discovery = async () => Response.json({ provider: "custom_openai", models: ["new-model", "new-model", ""] });
  await click("Refresh models");
  assert.equal(requests[0].path, "/api/models?provider=custom_openai");
  const headers = requests[0].headers;
  assert.equal(headers.get("X-Custom-OpenAI-Key"), "mock-custom");
  assert.equal(headers.get("X-Custom-OpenAI-Base"), "https://custom.example/v1");
  assert.deepEqual([...headers.keys()].sort(), ["x-custom-openai-base", "x-custom-openai-key", "x-demo-user"]);
  assert.equal(select("Text model").querySelectorAll('option[value="new-model"]').length, 1);
  assert.equal(select("Vision model").querySelector('option[value="new-model"]'), null);
  await choose("Text model", "new-model");
  assert.equal(select("Text reasoning effort").disabled, true);
  discovery = async () => Response.json({ detail: "Model service unavailable" }, { status: 503 });
  await click("Refresh models");
  assert.match(document.body.textContent!, /Model service unavailable/);
  assert.equal(select("Text model").value, "new-model");
  await choose("Vision provider", "gemini");
  await choose("Vision model", "gemini-4-neon");
  await choose("Vision reasoning effort", "xhigh");
  await click("Save");
  const saved = configHeaders(readConfig());
  assert.equal(saved["X-Model-Designer"], "legacy-designer");
  assert.equal(saved["X-Model-Enhancer"], "new-model");
  assert.equal(saved["X-Text-Reasoning-Effort"], undefined);
  assert.equal(saved["X-Model-Ingest"], "gemini-4-neon");
  assert.equal(saved["X-Vision-Reasoning-Effort"], "xhigh");
});

test("Refreshed vision options retain verified effort levels and omit known non-vision models", async () => {
  await openSettings();
  await choose("Vision provider", "openrouter");
  discovery = async () => Response.json({
    provider: "openrouter", models: ["openai/gpt-6.3-astra", "google/gemini-nano-banana-3", "future/model"],
  });
  await click("Refresh models");
  const fromProvider = select("Vision model").querySelector('optgroup[label="From provider"]');
  assert.ok(fromProvider);
  assert.equal(fromProvider.querySelectorAll("option").length, 2);
  assert.ok(!select("Vision model").textContent?.includes("google/gemini-nano-banana-3"));
  await choose("Vision model", "openai/gpt-6.3-astra");
  await choose("Vision reasoning effort", "high");
  await choose("Vision model", "future/model");
  assert.equal(select("Vision reasoning effort").getAttribute("aria-invalid"), "true");
  await choose("Vision reasoning effort", "");
  assert.ok(select("Vision reasoning effort").disabled);
});

test("A late response cannot leak across providers and a provider needs a model", async () => {
  await openSettings();
  await choose("Vision provider", "openai");
  assert.equal(button("Refresh models").disabled, true);
  await type('input[placeholder="sk-proj-…"]', "mock-direct");
  let finish!: (response: Response) => void;
  discovery = () => new Promise((resolve) => { finish = resolve; });
  await click("Refresh models");
  await choose("Vision provider", "anthropic");
  assert.equal(requests[0].signal?.aborted, true);
  await act(async () => finish(Response.json({ provider: "openai", models: ["late-response"] })));
  assert.ok(!select("Vision model").textContent?.includes("late-response"));
  await click("Save");
  assert.equal(window.localStorage.getItem("autodesign.config.v2"), null);
  assert.equal(select("Vision model").getAttribute("aria-invalid"), "true");
});

test("Coding controls preserve custom IDs, reject incompatible effort and smoke-test only draft headers", async () => {
  saveConfig({
    ...readConfig(),
    harnesses: { code_editor: "codex", code_editor_model: "gpt-6.3-astra", reasoning_effort: "xhigh" },
  });
  await openSettings();
  await click("Coding Agent");
  assert.equal(select("Reasoning effort").value, "xhigh");
  await choose("Model version", "Custom model ID");
  await type('[aria-label="Model version · Custom model ID"]', "future-model");
  assert.equal(select("Reasoning effort").getAttribute("aria-invalid"), "true");
  assert.equal(button("Test coding agent").disabled, true);
  await click("Save");
  assert.equal(readConfig().harnesses.code_editor_model, "gpt-6.3-astra");
  await choose("Reasoning effort", "");
  await click("Test coding agent");
  const smoke = requests.find((r) => r.path === "/api/coding-agent/smoke");
  assert.ok(smoke);
  assert.equal(smoke.headers.get("X-Code-Editor-Model"), "future-model");
  assert.equal(smoke.headers.has("X-Coding-Reasoning-Effort"), false);
  await click("OpenResearch");
  await choose("Submitter model", "gpt-6.2-sol");
  await click("Save");
  assert.equal(readConfig().harnesses.designer_author_model, "future-model");
  assert.equal(readConfig().openresearch.model, "gpt-6.2-sol");
});

test("Every coding harness offers a custom ID and Antigravity uses its own effort levels and login", async () => {
  await openSettings();
  await click("Coding Agent");
  for (const name of ["Codex", "Claude Code", "DeepSeek Harness", "OpenCode", "Pi", "Antigravity"]) {
    await click(name);
    await choose("Model version", "Custom model ID");
    assert.ok(document.querySelector('[aria-label="Model version · Custom model ID"]'), name);
  }
  await choose("Model version", "gemini-4-neon");
  await choose("Reasoning effort", "high");
  assert.ok(!select("Reasoning effort").textContent?.includes("xhigh"));
  assert.match(document.body.textContent!, /Sign in with the local agy CLI/);
  assert.ok(!requests.some(({ path }) => path.includes("harness=agy")));
  await click("Save");
  assert.equal(readConfig().harnesses.code_editor, "agy");
  assert.equal(configHeaders(readConfig())["X-Coding-Reasoning-Effort"], "high");
});

test("Hosted mode disables custom endpoints and preserves separate author and editor picks on Save", async () => {
  const picks = {
    code_editor: "claude", code_editor_model: "claude-opus-5-5",
    designer_author: "codex", designer_author_model: "private-author",
  } as const;
  saveConfig({ ...readConfig(), harnesses: picks });
  await openSettings(true);
  assert.equal(select("Text provider").querySelector<HTMLOptionElement>('option[value="custom_openai"]')?.disabled, true);
  assert.equal(document.querySelector('input[placeholder="your-api-key"]'), null);
  await click("Coding Agent");
  assert.match(document.body.textContent!, /author uses private-author/);
  assert.equal(select("Reasoning effort").disabled, true);
  await click("Claude Code");
  await click("Save");
  assert.deepEqual(readConfig().harnesses, picks);
});

test("Helper controls and feedback are localized in Chinese and Korean", () => {
  for (const key of [
    "These settings apply only to helper agents. Select a provider to refresh its model list.",
    "enhancer · claim graph · outline · paper memory · composer",
    "Text provider", "Refresh models", "Vision reasoning effort", "Submitter model", "Custom model ID",
  ]) {
    for (const lang of ["zh", "ko"] as const) assert.notEqual(translate(lang, key), key);
  }
});

test("Repair labels shorten current model names while retry uses the exact provider-qualified ID", async () => {
  let chosen: string | undefined;
  useApp.setState({ ui_language: "en", retryRun: async (_id, model) => { chosen = model; return "mock-retry"; } });
  root = createRoot(document.body.appendChild(document.createElement("div")));
  for (const [id, label] of [
    ["anthropic/claude-opus-5.5", "Claude Opus 5.5"],
    ["claude-opus-5-5", "Claude Opus 5.5"],
    ["moonshotai/kimi-k3.1-pro", "Kimi K3.1 Pro"],
  ]) {
    await act(async () => root!.render(React.createElement(FailureCard, {
      m: {
        id: "failed", role: "assistant", text: "", ts: 0,
        failure: { status: "error", produced_files: [], suggested_designer: id },
      },
    })));
    await click("Repair with " + label);
    assert.equal(chosen, id);
  }
});
