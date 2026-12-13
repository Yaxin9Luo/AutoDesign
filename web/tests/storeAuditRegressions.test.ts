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
const { effectiveArtifactType, useApp, useConversationList } = await vite.ssrLoadModule("/src/lib/store.ts") as
  typeof import("../src/lib/store.ts");
const { PAPER_BUNDLE_ARTIFACT_ORDER } = await vite.ssrLoadModule("/src/lib/paper_bundle.ts") as
  typeof import("../src/lib/paper_bundle.ts");
const { ArtifactDownloadMenu } = await vite.ssrLoadModule("/src/components/ArtifactDownloadMenu.tsx") as
  typeof import("../src/components/ArtifactDownloadMenu.tsx");
const { openResearchStatusLabel } = await vite.ssrLoadModule("/src/lib/openresearch.ts") as
  typeof import("../src/lib/openresearch.ts");
await vite.close();

import type { Artifact, Conversation, Message } from "../src/lib/types.ts";

test("format inference respects explicit choices and ignores words inside the subject", () => {
  for (const [brief, expected] of [
    ["Poster about representation learning", "poster"],
    ["A poster for composite materials", "poster"],
    ["type: poster\nA review of video models", "poster"],
    ["artifact_type: landing\nAn introduction to presentations", "landing"],
    ["Make a PowerPoint about genetics", "deck"],
    ["生成12张PPT幻灯片", "deck"],
    ["再给这个paper生成一个page", "landing"],
    ["Export the slides to MP4", "video"],
  ] as const) {
    assert.equal(effectiveArtifactType(null, brief), expected, brief);
  }
  assert.equal(effectiveArtifactType("poster", "type: video"), "poster");
});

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

test("a reload leaves idle chats usable, including ones stored with a spurious pending flag", async () => {
  resetStore([conversation("idle"), busyConversation()]);
  const key = "autodesign.web.v1";
  const stored = JSON.parse(window.localStorage.getItem(key)!);
  assert.equal(stored.state.conversations.idle.pending, undefined);
  // Earlier builds wrote pending=true whenever both run ids were absent.
  stored.state.conversations.idle.pending = true;
  window.localStorage.setItem(key, JSON.stringify(stored));
  await useApp.persist.rehydrate();
  assert.equal(useApp.getState().conversations.idle.pending, undefined);
  assertLiveRunUntouched();
});

test("transient changes skip storage and rapid edits persist together before leaving the page", async () => {
  resetStore([conversation("draft", {
    active_artifact_id: "art_v1", artifacts: { art_v1: htmlArtifact("art_v1") },
  })]);
  const storage = window.localStorage;
  const writes: string[] = [];
  Object.assign(globalThis, { window: { localStorage: {
    setItem(name: string, value: string) {
      if (name === "autodesign.web.v1") writes.push(value);
      storage.setItem(name, value);
    },
  } } });
  try {
    for (let i = 1; i <= 10; i++) useApp.setState({ active_slide_idx: i });
    assert.equal(writes.length, 0);
    for (let i = 1; i <= 10; i++) {
      useApp.getState().setSidebarWidth("history", 250 + i);
      useApp.getState().updateLayer("headline", { text: `Draft ${i}` });
    }
    assert.equal(writes.length, 0);
    window.dispatchEvent(new window.Event("pagehide"));
    assert.equal(writes.length, 1);
    const state = JSON.parse(writes[0]).state;
    assert.equal(state.history_sidebar_width, 260);
    assert.equal(state.conversations.draft.pending_edits.art_v1.layers.headline.text, "Draft 10");
    useApp.getState().setSidebarWidth("history", 300);
    await new Promise((resolve) => setTimeout(resolve, 200));
    assert.equal(writes.length, 2);
    assert.equal(JSON.parse(writes[1]).state.history_sidebar_width, 300);
  } finally {
    Object.assign(globalThis, { window });
  }
});

test("exceeding quota even for the current chat preserves the last recoverable history", () => {
  resetStore([conversation("saved"), conversation("other")]);
  const key = "autodesign.web.v1";
  const previous = window.localStorage.getItem(key);
  assert.ok(previous);
  let attempts = 0;
  const storage = {
    setItem() {
      attempts++;
      throw new DOMException("Full", "QuotaExceededError");
    },
    removeItem: (name: string) => window.localStorage.removeItem(name),
  };
  Object.assign(globalThis, { window: { localStorage: storage } });
  try {
    useApp.getState().newConversation();
    assert.equal(attempts, 2);
    assert.equal(window.localStorage.getItem(key), previous);
  } finally {
    Object.assign(globalThis, { window });
  }
});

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

test("a late OpenResearch acknowledgement leaves a newly started run intact", async () => {
  const busy = busyConversation("poster");
  resetStore([{ ...busy, run_id: undefined, pending: false, messages: [] }]);
  const ack = deferred<Response>();
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/openresearch/projects") return ack.promise;
    return jsonResponse({ status: "submitted", job_id: "job-1", artifact_id: "art_done" });
  });
  try {
    const submission = useApp.getState().submitOpenResearchProject("art_done");
    const duplicate = useApp.getState().submitOpenResearchProject("art_done");
    useApp.setState({ conversations: { [busy.id]: busy } });
    ack.resolve(jsonResponse({ job_id: "job-1", status: "running" }));
    await Promise.all([submission, duplicate]);
    assertLiveRunUntouched();
    assert.equal(fetchMock.calls.filter((call) => call.method === "POST").length, 1);
    assert.equal(useApp.getState().conversations[busy.id].artifacts.art_done.openresearch?.status, "submitted");
  } finally {
    fetchMock.restore();
  }
});

test("OpenResearch timeout leaves a checkable job and retry only fetches status", async () => {
  const busy = busyConversation("poster");
  resetStore([{ ...busy, run_id: undefined, pending: false, messages: [] }]);
  const now = Date.now;
  const result = { job_id: "job-1", artifact_id: "art_done" };
  let status = "running";
  const fetchMock = installFetch((call) => {
    if (call.method === "POST") return jsonResponse({ job_id: "job-1", status });
    if (status === "running") Date.now = () => now() + 3_600_001;
    return jsonResponse({ ...result, status });
  });
  const research = () => useApp.getState().conversations[busy.id].artifacts.art_done.openresearch;
  try {
    await useApp.getState().submitOpenResearchProject("art_done");
    Date.now = now;
    assert.equal(research()?.job_id, "job-1");
    assert.equal(openResearchStatusLabel(research()), "Check status");
    status = "submitted";
    await useApp.getState().submitOpenResearchProject("art_done");
    assert.equal(research()?.status, "submitted");
    assert.equal(research()?.polling_paused, undefined);
    assert.deepEqual(fetchMock.calls.map((call) => [call.method, call.url]), [
      ["POST", "/api/openresearch/projects"],
      ["GET", "/api/openresearch/projects/job-1"],
      ["GET", "/api/openresearch/projects/job-1"],
    ]);
  } finally {
    Date.now = now;
    fetchMock.restore();
  }
});

test("a disconnected OpenResearch poll reattaches once on reload without stealing the run slot", async () => {
  const busy = busyConversation("poster");
  busy.artifacts.art_done.openresearch = { status: "running", job_id: "job-2" };
  resetStore([busy, conversation("other")]);
  const reply = deferred<Response>();
  let online = false;
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/paper-bundles") return jsonResponse([]);
    if (!online) throw new Error("Disconnected");
    return reply.promise;
  });
  const research = () => useApp.getState().conversations[busy.id].artifacts.art_done.openresearch;
  try {
    await useApp.getState().checkOpenResearchStatus();
    assert.equal(research()?.error, "Disconnected");
    assert.equal(openResearchStatusLabel(research()), "Check status");
    online = true;
    await useApp.persist.rehydrate();
    assert.equal(openResearchStatusLabel(research()), "Submitting");
    useApp.getState().switchConversation("other");
    useApp.getState().switchConversation(busy.id);
    await useApp.getState().checkOpenResearchStatus("art_done");
    reply.resolve(jsonResponse({ job_id: "job-2", artifact_id: "art_done", status: "submitted" }));
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(research()?.status, "submitted");
    assertLiveRunUntouched();
    assert.deepEqual(fetchMock.calls.filter((call) => call.url.includes("openresearch"))
      .map((call) => [call.method, call.url]), [
      ["GET", "/api/openresearch/projects/job-2"],
      ["GET", "/api/openresearch/projects/job-2"],
    ]);
  } finally {
    fetchMock.restore();
  }
});

test("a late OpenResearch status cannot replace a newer job on the same artifact", async () => {
  const busy = busyConversation("poster");
  busy.artifacts.art_done.openresearch = { status: "running", job_id: "older" };
  resetStore([busy]);
  const reply = deferred<Response>();
  const fetchMock = installFetch(() => reply.promise);
  try {
    const checking = useApp.getState().checkOpenResearchStatus();
    const newer = busyConversation("poster");
    newer.artifacts.art_done.openresearch = { status: "running", job_id: "newer" };
    resetStore([newer]);
    reply.resolve(jsonResponse({ status: "submitted", job_id: "older", artifact_id: "art_done" }));
    await checking;
    assert.equal(useApp.getState().conversations[busy.id].artifacts.art_done.openresearch?.job_id, "newer");
  } finally {
    fetchMock.restore();
  }
});

test("reopening a poster checks its running job even if history still lists an older result", async () => {
  const poster = htmlArtifact("art_done", "poster");
  resetStore([conversation("other"), conversation("poster", {
    active_artifact_id: poster.artifact_id,
    artifacts: { art_done: { ...poster, openresearch: { status: "running", job_id: "current" } } },
  })]);
  const previous = { ...poster, openresearch: { status: "submitted", job_id: "previous" } };
  const fetchMock = installFetch(({ url }) => {
    if (url.startsWith("/api/history")) return jsonResponse({
      conversations: { poster: {
        ...serverSummary("poster", 20), artifacts: { art_done: previous }, active_artifact_id: "art_done",
      } },
    });
    if (url === "/api/paper-bundles") return jsonResponse([]);
    return jsonResponse({ status: "submitted", job_id: "current", artifact_id: "art_done" });
  });
  try {
    await useApp.getState().loadServerHistory();
    useApp.getState().switchConversation("poster");
    await new Promise((resolve) => setImmediate(resolve));
    const job = useApp.getState().conversations.poster.artifacts.art_done.openresearch;
    assert.deepEqual([job?.job_id, job?.status], ["current", "submitted"]);
    assert.deepEqual(fetchMock.calls.filter((call) => call.url.includes("openresearch"))
      .map((call) => [call.method, call.url]), [["GET", "/api/openresearch/projects/current"]]);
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

async function withDownloadMenu(
  action: (selectAndDownload: (option: string) => Promise<void>, downloads: string[]) => Promise<void>,
) {
  const artifact = htmlArtifact("art_v1");
  resetStore([conversation("draft", {
    artifacts: { art_v1: artifact }, active_artifact_id: "art_v1",
  })]);
  useApp.getState().updateLayer("headline", { text: "Edited" });
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  const downloads: string[] = [];
  const capture = (event: MouseEvent) => {
    const link = event.target as HTMLAnchorElement;
    if (link.tagName !== "A") return;
    event.preventDefault();
    downloads.push(link.pathname);
  };
  document.addEventListener("click", capture, true);
  try {
    await act(async () => { root.render(React.createElement(ArtifactDownloadMenu, { artifact })); });
    await act(async () => { container.querySelector("button")!.click(); });
    await action(async (option) => {
      const buttons = Array.from(document.querySelectorAll("button"));
      const format = buttons.find((button) => button.textContent?.startsWith(option));
      assert.ok(format);
      await act(async () => { format.click(); });
      await act(async () => { buttons.at(-1)!.click(); });
    }, downloads);
  } finally {
    document.removeEventListener("click", capture, true);
    await act(async () => { root.unmount(); });
    container.remove();
  }
}

test("PDF, standalone and original downloads use the replacement artifact and its URL", async () => {
  for (const [option, format] of [
    ["PDF", "pdf"], ["Standalone HTML", "standalone_html"], ["Original HTML", "original_html"],
  ]) {
    const saved = { ...savedArtifact("art_v2", "Edited"), download_url: "/runs/v2/new.html" };
    const fetchMock = installFetch(({ url }) => {
      if (url === "/api/edits/apply") return jsonResponse({ artifact: saved });
      if (url === "/api/artifacts/export") return jsonResponse({ url: "/export/v2", filename: "export" });
      return jsonResponse({});
    });
    try {
      await withDownloadMenu(async (download, downloads) => {
        await download(option);
        assert.equal(fetchMock.calls[0]?.url, "/api/edits/apply");
        const exported = fetchMock.calls.find((call) => call.url === "/api/artifacts/export");
        if (format === "original_html") {
          assert.equal(exported, undefined);
          assert.deepEqual(downloads, [saved.download_url]);
        } else {
          assert.deepEqual(JSON.parse(String(exported?.body)), { artifact: saved, format });
          assert.deepEqual(downloads, ["/export/v2"]);
        }
        const event = fetchMock.calls.find((call) => call.url === "/api/design-events");
        assert.equal(JSON.parse(String(event?.body)).artifact_id, "art_v2");
      });
    } finally {
      fetchMock.restore();
    }
  }
});

test("every download option keeps save errors visible and never exports the old file", async () => {
  const fetchMock = installFetch(() => jsonResponse({
    message: { text: "Could not save this edit" }, artifact: null,
  }));
  try {
    await withDownloadMenu(async (download, downloads) => {
      for (const option of ["PDF", "Standalone HTML", "Original HTML", "PowerPoint"]) {
        await download(option);
        assert.match(document.body.textContent ?? "", /Could not save this edit/);
      }
      assert.deepEqual(downloads, []);
      assert.deepEqual(fetchMock.calls.map((call) => call.url), Array(4).fill("/api/edits/apply"));
      assert.ok(useApp.getState().conversations.draft.pending_edits?.art_v1);
    });
  } finally {
    fetchMock.restore();
  }
});

test("an export drains edits made during its own save without following a conversation switch", async () => {
  const draft = conversation("draft", {
    artifacts: { art_v1: htmlArtifact("art_v1") }, active_artifact_id: "art_v1",
  });
  resetStore([draft, conversation("other")]);
  const first = deferred<Response>();
  const fetchMock = installFetch((call) => {
    const form = call.body as FormData;
    return form.get("run_id") === "v1" ? first.promise
      : jsonResponse({ artifact: savedArtifact("art_v3", "Second") });
  });
  try {
    useApp.getState().updateLayer("headline", { text: "First" });
    const exporting = useApp.getState().prepareArtifactExport("art_v1");
    useApp.getState().updateLayer("headline", { text: "Second" });
    useApp.getState().switchConversation("other");
    first.resolve(jsonResponse({ artifact: savedArtifact("art_v2", "First") }));
    const source = await exporting;
    assert.deepEqual(source, savedArtifact("art_v3", "Second"));
    assert.deepEqual(fetchMock.calls.map(({ body }) => (body as FormData).get("run_id")), ["v1", "v2"]);
    assert.equal(useApp.getState().current_conversation_id, "other");
    assert.deepEqual(useApp.getState().conversations.draft.pending_edits, {});
  } finally {
    fetchMock.restore();
  }
});

test("deleting an HTML deck or landing layer survives the edit request", async () => {
  for (const type of ["deck", "landing"] as const) {
    const source = htmlArtifact("art_v1", type);
    source.native_file_url = `/runs/v1/${type === "deck" ? "deck" : "index"}.html`;
    resetStore([conversation("conv-edit", {
      artifacts: { art_v1: source },
      active_artifact_id: "art_v1",
    })]);
    const fetchMock = installFetch(() => jsonResponse({
      artifact: { ...source, artifact_id: "art_v2", layers: [] },
    }));
    try {
      const deletion = { kind: "dom_delete", target_id: "headline" } as const;
      useApp.getState().recordHtmlLayoutPatch(deletion);
      await useApp.getState().flushAutoSave();
      assert.equal(fetchMock.calls[0]?.url, "/api/edits/apply");
      const form = fetchMock.calls[0].body as FormData;
      assert.deepEqual(JSON.parse(String(form.get("edits_json"))), { layout: [deletion] });
    } finally {
      fetchMock.restore();
    }
  }
});

test("a save that produces no artifact keeps edits and blocks export of the old file", async () => {
  resetStore([conversation("conv-edit", {
    artifacts: { art_v1: htmlArtifact("art_v1") },
    active_artifact_id: "art_v1",
  })]);
  const fetchMock = installFetch(() => jsonResponse({
    message: { id: "failed", role: "assistant", text: "No final artifact", ts: 1, status: "error" },
    artifact: null,
  }));
  try {
    useApp.getState().updateLayer("headline", { text: "Edited" });
    await assert.rejects(useApp.getState().exportArtifactPptx(), /No final artifact/);
    assert.deepEqual(fetchMock.calls.map((call) => call.url), ["/api/edits/apply"]);
    assert.ok(useApp.getState().conversations["conv-edit"].pending_edits?.art_v1);
    assert.equal(useApp.getState().autosave_state, "error");
  } finally {
    fetchMock.restore();
  }
});

test("a delayed save cannot move the canvas or a queued export to a different draft", async () => {
  resetStore([conversation("conv-edit", {
    artifacts: { art_v1: htmlArtifact("art_v1"), art_other: htmlArtifact("art_other") },
    active_artifact_id: "art_v1",
  })]);
  const firstSave = deferred<Response>();
  const fetchMock = installFetch((call) => {
    if (call.url === "/api/edits/apply") return firstSave.promise;
    if (call.url === "/api/design-events") return jsonResponse({});
    return jsonResponse({ detail: "stop here" }, 500);
  });
  try {
    useApp.getState().updateLayer("headline", { text: "Edited" });
    const saving = useApp.getState().flushAutoSave();
    const exporting = useApp.getState().exportArtifactPptx("art_v1");
    useApp.getState().enterCanvas("art_other");
    useApp.getState().updateLayer("headline", { text: "New draft" });
    firstSave.resolve(jsonResponse({ artifact: savedArtifact("art_v2", "Edited") }));
    await saving;
    await exporting.catch(() => undefined);
    const current = useApp.getState().conversations["conv-edit"];
    assert.equal(current.active_artifact_id, "art_other");
    assert.ok(current.pending_edits?.art_other);
    assert.equal(fetchMock.calls.filter((call) => call.url === "/api/edits/apply").length, 1);
    const exported = fetchMock.calls.find((call) => call.url === "/api/artifacts/export/pptx-run");
    assert.equal(JSON.parse(String(exported?.body)).artifact.artifact_id, "art_v2");
  } finally {
    fetchMock.restore();
  }
});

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
