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

import type { Artifact, Conversation } from "../src/lib/types.ts";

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

function htmlArtifact(id: string, text = "Original"): Artifact {
  return {
    artifact_id: id,
    name: `Artifact ${id}`,
    artifact_type: "landing",
    canvas: { w: 1200, h: 800 },
    native_file_url: `/runs/${id}/index.html`,
    native_format: "html",
    layers: [{
      layer_id: "headline",
      name: "Headline",
      kind: "text",
      z_index: 1,
      text,
    }],
  };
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

test("deletion ignores client message ids and run paths quoted in a user prompt", async () => {
  resetStore([
    conversation("conv-keep"),
    conversation("conv-drop", {
      messages: [
        { id: "msg_1_local", role: "user", text: "Look at out/runs/20260710-120000-aaaaaaaa/", ts: 1 },
        { id: "msg_2_local", role: "assistant", text: "Not started", status: "error", ts: 2 },
        { id: "msg_20260710-130000-bbbbbbbb", role: "assistant", text: "Done", status: "done", ts: 3 },
      ],
    }),
  ]);
  const fetchMock = installFetch(() => jsonResponse({ ok: true }));
  try {
    useApp.getState().deleteConversation("conv-drop");
    assert.deepEqual(fetchMock.calls.map((call) => call.url).sort(), [
      "/api/history/conversations/conv-drop",
      "/api/history/conversations/server_run_20260710-130000-bbbbbbbb",
    ]);
  } finally {
    fetchMock.restore();
  }
});

test("deleting the current chat opens the next summary with its messages loaded", async () => {
  resetStore([
    conversation("conv-drop"),
    conversation("next", { history_summary: true, history_message_count: 1 }),
  ]);
  const fetchMock = installFetch((call) => {
    if (call.method === "DELETE") return jsonResponse({ ok: true });
    assert.equal(call.url, "/api/history/conversations/next");
    return jsonResponse({
      conversation: conversation("next", {
        messages: [{ id: "hello", role: "user", text: "My other draft", ts: 1 }],
      }),
    });
  });
  try {
    useApp.getState().deleteConversation("conv-drop");
    await settle();
    assert.equal(useApp.getState().current_conversation_id, "next");
    assert.equal(useApp.getState().conversations.next.messages[0]?.text, "My other draft");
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

// ---- PowerPoint export after an unsaved edit exports the saved version ----

test("export right after an edit sends the artifact that contains the edit", async () => {
  const source = htmlArtifact("art_v1");
  resetStore([conversation("conv-export", {
    artifacts: { [source.artifact_id]: source },
    active_artifact_id: source.artifact_id,
  })]);
  let exported: Artifact | undefined;
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/edits/apply") {
      return jsonResponse({
        message: { id: "saved-1", role: "assistant", text: "", ts: 1, status: "done" },
        artifact: htmlArtifact("art_v2", "Edited"),
      });
    }
    if (call.url === "/api/artifacts/export/pptx-run") {
      exported = (JSON.parse(String(call.body)) as { artifact: Artifact }).artifact;
      return jsonResponse({ detail: "stop here" }, 500);
    }
    return jsonResponse({ detail: "unexpected" }, 404);
  });
  try {
    useApp.getState().updateLayer("headline", { text: "Edited" });
    await useApp.getState().exportArtifactPptx("art_v1").catch(() => undefined);
    assert.ok(exported, "export request was not sent");
    assert.equal(exported.artifact_id, "art_v2");
    assert.equal(exported.layers[0].text, "Edited");
  } finally {
    fetchMock.restore();
  }
});
