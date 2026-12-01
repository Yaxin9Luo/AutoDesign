import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Window } from "happy-dom";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { createServer } from "vite";

const window = new Window({ url: "http://localhost/" });
Object.assign(globalThis, {
  window,
  document: window.document,
  localStorage: window.localStorage,
  IS_REACT_ACT_ENVIRONMENT: true,
});

const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { useApp, useConversationList } = await vite.ssrLoadModule("/src/lib/store.ts") as
  typeof import("../src/lib/store.ts");
const { PAPER_BUNDLE_ARTIFACT_ORDER } = await vite.ssrLoadModule("/src/lib/paper_bundle.ts") as
  typeof import("../src/lib/paper_bundle.ts");
await vite.close();

import type { Artifact, Conversation, Message } from "../src/lib/types.ts";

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

function htmlArtifact(id: string, artifactType: Artifact["artifact_type"] = "landing"): Artifact {
  return {
    artifact_id: id,
    name: `Artifact ${id}`,
    artifact_type: artifactType,
    canvas: { w: 1200, h: 800 },
    native_file_url: `/runs/${id}/${artifactType === "poster" ? "poster" : "index"}.html`,
    native_format: "html",
    layers: [{
      layer_id: "headline",
      name: "Headline",
      kind: "text",
      z_index: 1,
      text: "Original",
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

// ---- export / retry / resume / OpenResearch must not steal a live run slot ----

const LIVE_RUN = "run-live";

function busyConversation(artifactType: Artifact["artifact_type"] = "landing"): Conversation {
  const artifact = htmlArtifact("art_done", artifactType);
  const failure: Message = {
    id: "failed-earlier",
    run_id: "run-old",
    role: "assistant",
    text: "Connection lost",
    ts: 2,
    status: "error",
    task_type: "generate",
    task_payload: { artifact_type: artifactType },
    failure: { status: "connection_lost", artifact_type: artifactType, produced_files: [] },
  };
  return conversation("conv-busy", {
    pending: true,
    run_id: LIVE_RUN,
    artifacts: { [artifact.artifact_id]: artifact },
    active_artifact_id: artifact.artifact_id,
    poster_palette_id: "academic_blue",
    messages: [
      {
        id: "user-old",
        role: "user",
        text: "Make a page",
        ts: 1,
        status: "done",
        task_type: "generate",
        task_payload: { artifact_type: artifactType },
      },
      failure,
      { id: "user-live", role: "user", text: "Another page", ts: 3, status: "done" },
      { id: "live", role: "assistant", text: "", ts: 4, status: "streaming", run_id: LIVE_RUN },
    ],
  });
}

function assertLiveRunUntouched() {
  const conv = useApp.getState().conversations["conv-busy"]!;
  assert.equal(conv.pending, true);
  assert.equal(conv.run_id, LIVE_RUN);
  const live = conv.messages.find((message) => message.id === "live");
  assert.equal(live?.status, "streaming");
}

test("retry does not take the run slot of a conversation with a live run", async () => {
  resetStore([busyConversation()]);
  const fetchMock = installFetch(() => jsonResponse({ detail: "boom" }, 500));
  try {
    await assert.rejects(useApp.getState().retryRun("failed-earlier"), /already running/);
    assert.deepEqual(fetchMock.calls.map((call) => call.url), []);
    assertLiveRunUntouched();
  } finally {
    fetchMock.restore();
  }
});

test("resume does not take the run slot of a conversation with a live run", async () => {
  resetStore([busyConversation()]);
  const fetchMock = installFetch(() => jsonResponse({ detail: "boom" }, 500));
  try {
    await assert.rejects(useApp.getState().resumeRun("failed-earlier"), /already running/);
    assert.deepEqual(fetchMock.calls.map((call) => call.url), []);
    assertLiveRunUntouched();
  } finally {
    fetchMock.restore();
  }
});

test("PowerPoint export refuses to start while the conversation has a live run", async () => {
  resetStore([busyConversation()]);
  const fetchMock = installFetch(() => jsonResponse({ detail: "boom" }, 500));
  try {
    await assert.rejects(
      useApp.getState().exportArtifactPptx("art_done"),
      /already running/,
    );
    assert.deepEqual(fetchMock.calls.map((call) => call.url), []);
    assertLiveRunUntouched();
  } finally {
    fetchMock.restore();
  }
});

test("OpenResearch submission does not take the run slot of a live run", async () => {
  resetStore([busyConversation("poster")]);
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/openresearch/projects") {
      return jsonResponse({ job_id: "job-1", status: "running" });
    }
    if (call.url === "/api/openresearch/projects/job-1") {
      return jsonResponse({
        status: "ready",
        job_id: "job-1",
        source_run_id: "done",
        artifact_id: "art_done",
      });
    }
    return jsonResponse({}, 200);
  });
  try {
    await useApp.getState().submitOpenResearchProject("art_done");
    assert.deepEqual(
      fetchMock.calls.map((call) => call.url).filter((url) => url.startsWith("/api/openresearch")),
      [],
    );
    assertLiveRunUntouched();
    const openresearch = useApp.getState().conversations["conv-busy"]!.artifacts.art_done.openresearch;
    assert.equal(openresearch?.status, "error");
    assert.match(openresearch?.error ?? "", /already running/);
  } finally {
    fetchMock.restore();
  }
});

// ---- deleted conversations stay deleted after a reload ----

function serverSummary(id: string, updatedAt: number) {
  return {
    id,
    title: `Server ${id}`,
    created_at: updatedAt,
    updated_at: updatedAt,
    message_count: 2,
    artifacts: {},
    active_artifact_id: null,
  };
}

test("a deleted conversation is not re-imported from server history after a reload", async () => {
  resetStore([
    conversation("conv-keep", { updated_at: 20 }),
    conversation("conv-drop", { updated_at: 10 }),
  ], "conv-keep");
  useApp.getState().deleteConversation("conv-drop");
  assert.equal(useApp.getState().conversations["conv-drop"], undefined);

  // Reload: rebuild the store from what was persisted.
  await useApp.persist.rehydrate();
  const fetchMock = installFetch((call) => {
    if (call.url.startsWith("/api/history")) {
      return jsonResponse({
        conversations: {
          "conv-keep": serverSummary("conv-keep", 20),
          "conv-drop": serverSummary("conv-drop", 10),
        },
        imported_runs: 2,
        user_isolated: false,
      });
    }
    if (call.url === "/api/paper-bundles") return jsonResponse([]);
    return jsonResponse({ detail: "unexpected" }, 404);
  });
  try {
    await useApp.getState().loadServerHistory();
    const ids = Object.keys(useApp.getState().conversations);
    assert.ok(ids.includes("conv-keep"));
    assert.equal(ids.includes("conv-drop"), false);
  } finally {
    fetchMock.restore();
  }
});

test("a deleted Paper All-in-One parent is not recreated by bundle recovery", async () => {
  resetStore([
    conversation("conv-keep", { updated_at: 20 }),
    conversation("bundle-parent", { updated_at: 10 }),
  ], "conv-keep");
  useApp.setState({ backend_info: { user_isolation: false } as never });
  useApp.getState().deleteConversation("bundle-parent");
  const children = Object.fromEntries(PAPER_BUNDLE_ARTIFACT_ORDER.map((artifactType) => [
    artifactType,
    {
      run_id: `run_${artifactType}`,
      artifact_type: artifactType,
      conversation_id: `bundle-child-${artifactType}`,
      input_slots: [{ name: "paper.pdf", expected_sha256: "c".repeat(64), expected_size: 1 }],
      request_digest: "a".repeat(64),
      expires_at: 100,
      state: "cancelled",
      terminal: true,
      process_free: true,
    },
  ]));
  const job = {
    schema_version: 1,
    job_id: "job-deleted",
    owner_id: "local",
    conversation_id: "bundle-parent",
    source_name: "paper.pdf",
    prompt_version: "1",
    state: "cancelled",
    children,
    request_digest: "b".repeat(64),
    revision: 2,
    created_at: 1,
    updated_at: 2,
    terminal: true,
    terminal_at: 2,
    cancel_requested: true,
    cancel_requested_at: 2,
    completed_children: [],
  };
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/paper-bundles") return jsonResponse([job]);
    return jsonResponse({ detail: "unexpected" }, 404);
  });
  try {
    await useApp.getState().recoverPaperBundles();
    const ids = Object.keys(useApp.getState().conversations);
    assert.equal(ids.includes("bundle-parent"), false);
    assert.equal(ids.some((id) => id.startsWith("bundle-child-")), false);
  } finally {
    fetchMock.restore();
    useApp.setState({ backend_info: null });
  }
});

// ---- edits made during a save survive; flushAutoSave waits for the save ----

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function savedArtifact(id: string, text: string): Artifact {
  const artifact = htmlArtifact(id);
  artifact.layers = [{ ...artifact.layers[0], text }];
  return artifact;
}

test("an edit made during a save is kept on the saved artifact", async () => {
  const source = htmlArtifact("art_v1");
  resetStore([conversation("conv-edit", {
    artifacts: { [source.artifact_id]: source },
    active_artifact_id: source.artifact_id,
  })]);
  const firstSave = deferred<Response>();
  const fetchMock = installFetch(() => firstSave.promise);
  try {
    useApp.getState().updateLayer("headline", { text: "First" });
    const first = useApp.getState().flushAutoSave();
    useApp.getState().updateLayer("headline", { text: "Second" });
    firstSave.resolve(jsonResponse({
      message: { id: "saved-1", role: "assistant", text: "", ts: 1, status: "done" },
      artifact: savedArtifact("art_v2", "First"),
    }));
    await first;

    const conv = useApp.getState().conversations["conv-edit"]!;
    assert.equal(conv.active_artifact_id, "art_v2");
    assert.equal(conv.pending_edits?.art_v1, undefined);
    assert.deepEqual(conv.pending_edits?.art_v2, { layers: { headline: { text: "Second" } } });
    assert.equal(conv.artifacts.art_v2.layers[0].text, "Second");
    assert.equal(useApp.getState().autosave_state, "editing");
  } finally {
    fetchMock.restore();
  }
});

test("an edit made while a save is in flight is saved by the next flush", async () => {
  const source = htmlArtifact("art_v1");
  resetStore([conversation("conv-edit", {
    artifacts: { [source.artifact_id]: source },
    active_artifact_id: source.artifact_id,
  })]);
  const firstSave = deferred<Response>();
  const applied: Array<{ run_id: string; edits: unknown }> = [];
  const fetchMock = installFetch((call) => {
    assert.equal(call.url, "/api/edits/apply");
    const form = call.body as FormData;
    applied.push({
      run_id: String(form.get("run_id")),
      edits: JSON.parse(String(form.get("edits_json"))),
    });
    if (applied.length === 1) return firstSave.promise;
    return jsonResponse({
      message: { id: "saved-2", role: "assistant", text: "", ts: 2, status: "done" },
      artifact: savedArtifact("art_v3", "Second"),
    });
  });
  try {
    useApp.getState().updateLayer("headline", { text: "First" });
    const first = useApp.getState().flushAutoSave();
    assert.equal(applied.length, 1);

    // The user keeps typing while the first save is on the wire, then saves again.
    useApp.getState().updateLayer("headline", { text: "Second" });
    let secondDone = false;
    const second = useApp.getState().flushAutoSave().then(() => { secondDone = true; });
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(secondDone, false, "flushAutoSave must wait for the in-flight save");

    firstSave.resolve(jsonResponse({
      message: { id: "saved-1", role: "assistant", text: "", ts: 1, status: "done" },
      artifact: savedArtifact("art_v2", "First"),
    }));
    await first;
    await second;

    assert.equal(applied.length, 2);
    assert.equal(applied[1].run_id, "v2");
    assert.deepEqual(
      (applied[1].edits as { layers: Record<string, { text?: string }> }).layers.headline.text,
      "Second",
    );
    const conv = useApp.getState().conversations["conv-edit"]!;
    assert.equal(conv.active_artifact_id, "art_v3");
    assert.deepEqual(conv.pending_edits, {});
    assert.equal(useApp.getState().autosave_state, "saved");
  } finally {
    fetchMock.restore();
  }
});

// ---- the history list selector does not re-render on unrelated changes ----

test("useConversationList keeps its result stable across unrelated store changes", async () => {
  resetStore([
    conversation("conv-a", { updated_at: 2 }),
    conversation("conv-b", { updated_at: 1 }),
  ]);
  let renders = 0;
  let lastIds: string[] = [];
  function Probe() {
    const list = useConversationList();
    renders += 1;
    lastIds = list.map((c) => c.id);
    return null;
  }
  const container = document.createElement("div");
  document.body.appendChild(container as unknown as Node);
  const root = createRoot(container as unknown as Element);
  try {
    await act(async () => { root.render(React.createElement(Probe)); });
    const baseline = renders;
    await act(async () => { useApp.setState({ autosave_state: "editing" }); });
    await act(async () => { useApp.setState({ grid_visible: false }); });
    assert.equal(renders, baseline, "unrelated store updates must not re-render the list");
    await act(async () => {
      useApp.setState((s) => ({
        conversations: {
          ...s.conversations,
          "conv-b": { ...s.conversations["conv-b"], updated_at: 3 },
        },
      }));
    });
    assert.deepEqual(lastIds, ["conv-b", "conv-a"]);
  } finally {
    await act(async () => { root.unmount(); });
  }
});
