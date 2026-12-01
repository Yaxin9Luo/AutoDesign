import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Window } from "happy-dom";
import { createServer } from "vite";

const window = new Window({ url: "http://localhost/" });
Object.assign(globalThis, {
  window,
  document: window.document,
  localStorage: window.localStorage,
});

const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { useApp } = await vite.ssrLoadModule("/src/lib/store.ts") as
  typeof import("../src/lib/store.ts");
await vite.close();

import type { Conversation } from "../src/lib/types.ts";

type FetchCall = { url: string; method: string; body?: BodyInit | null };

const jsonResponse = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

function installFetch(
  handler: (call: FetchCall) => Promise<Response> | Response,
): { calls: FetchCall[]; restore: () => void } {
  const original = globalThis.fetch;
  const calls: FetchCall[] = [];
  globalThis.fetch = (async (input: string | URL | Request, init?: RequestInit) => {
    const call = { url: String(input), method: init?.method ?? "GET", body: init?.body };
    calls.push(call);
    return handler(call);
  }) as typeof fetch;
  return { calls, restore: () => { globalThis.fetch = original; } };
}

function conversation(id: string, patch: Partial<Conversation> = {}): Conversation {
  return {
    id,
    title: id,
    created_at: 1,
    updated_at: 1,
    messages: [],
    artifacts: {},
    active_artifact_id: null,
    pending_edits: {},
    ...patch,
  };
}

function resetStore(conversations: Conversation[], currentId = conversations[0].id) {
  window.localStorage.clear();
  useApp.setState({
    conversations: Object.fromEntries(conversations.map((c) => [c.id, c])),
    current_conversation_id: currentId,
    deleted_conversation_ids: [],
    runs_progress: {},
    autosave_state: "idle",
    autosave_error: null,
  });
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

// ---- deleting a conversation is recorded on the server ----

test("deleting a conversation records it and its run-backed history ids on the server", async () => {
  resetStore([
    conversation("conv-keep", { updated_at: 20 }),
    conversation("conv-drop", { updated_at: 10, run_id: "run-1" }),
  ], "conv-keep");
  const fetchMock = installFetch(() => jsonResponse({ ok: true }));
  try {
    useApp.getState().deleteConversation("conv-drop");
    await settle();
    const deletes = fetchMock.calls
      .filter((call) => call.method === "DELETE")
      .map((call) => call.url)
      .sort();
    assert.deepEqual(deletes, [
      "/api/history/conversations/conv-drop",
      "/api/history/conversations/server_run_run-1",
    ]);
  } finally {
    fetchMock.restore();
  }
});

test("a deleted conversation does not come back as its run-backed server entry", async () => {
  resetStore([
    conversation("conv-keep", { updated_at: 20 }),
    conversation("conv-drop", { updated_at: 10, run_id: "run-1" }),
  ], "conv-keep");
  const fetchMock = installFetch((call) => {
    if (call.method === "DELETE") return jsonResponse({ ok: true });
    if (call.url.startsWith("/api/history")) {
      return jsonResponse({
        conversations: {
          "server_run_run-1": {
            id: "server_run_run-1",
            title: "Server run-1",
            created_at: 10,
            updated_at: 10,
            message_count: 2,
            artifacts: {},
            active_artifact_id: null,
            history_last_run: { run_id: "run-1", status: "done" },
          },
        },
        imported_runs: 1,
        user_isolated: false,
      });
    }
    if (call.url === "/api/paper-bundles") return jsonResponse([]);
    return jsonResponse({ detail: "unexpected" }, 404);
  });
  try {
    useApp.getState().deleteConversation("conv-drop");
    await settle();
    await useApp.persist.rehydrate();
    await useApp.getState().loadServerHistory();
    assert.equal(useApp.getState().conversations["server_run_run-1"], undefined);
  } finally {
    fetchMock.restore();
  }
});

test("a server delete failure does not break the local delete", async () => {
  resetStore([
    conversation("conv-keep", { updated_at: 20 }),
    conversation("conv-drop", { updated_at: 10 }),
  ], "conv-keep");
  const fetchMock = installFetch(() => jsonResponse({ detail: "down" }, 500));
  try {
    useApp.getState().deleteConversation("conv-drop");
    await settle();
    assert.equal(useApp.getState().conversations["conv-drop"], undefined);
    assert.ok(useApp.getState().deleted_conversation_ids.includes("conv-drop"));
  } finally {
    fetchMock.restore();
  }
});
