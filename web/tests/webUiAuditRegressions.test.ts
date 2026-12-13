import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Window } from "happy-dom";
import React, { act } from "react";
import { createServer } from "vite";

import type { HtmlLayoutPatch } from "../src/lib/types.ts";

const happyWindow = new Window({ url: "http://localhost/" });
Object.assign(globalThis, {
  window: happyWindow,
  document: happyWindow.document,
  Node: happyWindow.Node,
  HTMLElement: happyWindow.HTMLElement,
  Event: happyWindow.Event,
  MouseEvent: happyWindow.MouseEvent,
  KeyboardEvent: happyWindow.KeyboardEvent,
  ResizeObserver: happyWindow.ResizeObserver,
  CSS: happyWindow.CSS,
  IS_REACT_ACT_ENVIRONMENT: true,
});
// react-dom decides at load time whether the DOM supports `input` events, so
// load it only after the DOM globals exist.
const { createRoot } = await import("react-dom/client");

const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { PosterStyleEditor } = await vite.ssrLoadModule("/src/components/canvas/PosterStyleEditor.tsx") as
  typeof import("../src/components/canvas/PosterStyleEditor.tsx");
const { InPlaceEditor } = await vite.ssrLoadModule("/src/components/canvas/InPlaceEditor.tsx") as
  typeof import("../src/components/canvas/InPlaceEditor.tsx");
const { Canvas } = await vite.ssrLoadModule("/src/components/Canvas.tsx") as
  typeof import("../src/components/Canvas.tsx");
const { useApp } = await vite.ssrLoadModule("/src/lib/store.ts") as
  typeof import("../src/lib/store.ts");
const { AttemptReconciliation } = await vite.ssrLoadModule("/src/components/AttemptInspector.tsx") as
  typeof import("../src/components/AttemptInspector.tsx");
await vite.close();

function posterFrame(html: string): HTMLIFrameElement {
  const frameWindow = new Window({ url: "http://localhost/poster" });
  frameWindow.document.write(html);
  return { contentDocument: frameWindow.document } as unknown as HTMLIFrameElement;
}

function setColor(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

test("PosterStyleEditor keeps the poster's other colours when one colour changes", async () => {
  const patches: HtmlLayoutPatch[] = [];
  useApp.setState({
    ui_language: "en",
    selected_layer_ids: [],
    recordHtmlLayoutPatch: (patch: HtmlLayoutPatch) => { patches.push(patch); },
  });
  const iframe = posterFrame(`<!doctype html><html><head><style>
    .paper-poster { background: #f0f4f8; color: #222244; }
    .paper-poster .section-title { background: #0a5c36; }
    .paper-poster .metric { color: #c0392b; }
  </style></head><body><div class="paper-poster">
    <section class="poster-section" data-block-id="s1"><h2 class="section-title">Method</h2>
    <span class="metric">93%</span></section>
  </div></body></html>`);

  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  try {
    await act(async () => {
      root.render(React.createElement(PosterStyleEditor, { iframe, active: true }));
    });
    const inputs = [...container.querySelectorAll<HTMLInputElement>("input[type='color']")];
    assert.deepEqual(
      inputs.map((input) => input.value),
      ["#0a5c36", "#c0392b", "#f0f4f8", "#222244"],
    );

    await act(async () => { setColor(inputs[3]!, "#000000"); });

    assert.equal(patches.length, 1);
    assert.deepEqual(patches[0], {
      kind: "poster_style",
      scope: "global",
      styles: { accent: "#0a5c36", accent2: "#c0392b", background: "#f0f4f8", ink: "#000000" },
    });
  } finally {
    await act(async () => { root.unmount(); });
    container.remove();
  }
});

test("InPlaceEditor drops its HTML undo history when the active artifact changes", async () => {
  const noop = () => {};
  const conversation = (activeArtifactId: string) => ({
    active_artifact_id: activeArtifactId,
    pending_edits: {},
  });
  useApp.setState({
    ui_language: "en",
    selected_layer_ids: [],
    selected_paper_asset: null,
    current_conversation_id: "c1",
    conversations: { c1: conversation("v1") } as never,
    updateLayer: noop,
    recordHtmlLayoutPatch: noop,
    replaceActiveArtifactPendingEdits: noop,
    selectLayer: (id: string | null) => useApp.setState({ selected_layer_ids: id ? [id] : [] }),
    syncLayerInspection: noop,
    captureHistorySnapshot: noop,
    flushAutoSave: async () => {},
  });

  const frameWindow = new Window({ url: "http://localhost/poster" });
  frameWindow.document.write(`<!doctype html><html><body><div class="paper-poster">
    <p class="text" data-layer-id="t1" contenteditable="true">Version one</p>
  </div></body></html>`);
  const frameDoc = frameWindow.document;
  const iframe = document.createElement("iframe");
  Object.defineProperty(iframe, "contentDocument", { value: frameDoc });
  Object.defineProperty(iframe, "contentWindow", { value: frameWindow });
  document.body.appendChild(iframe);

  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  const poster = () => frameDoc.querySelector(".paper-poster")!;
  try {
    await act(async () => {
      root.render(React.createElement(InPlaceEditor, { iframe: iframe as unknown as HTMLIFrameElement }));
    });
    await act(async () => { iframe.dispatchEvent(new Event("load")); });
    await act(async () => {
      frameDoc.querySelector("[data-layer-id='t1']")!.dispatchEvent(new frameWindow.FocusEvent("focus"));
    });
    // A toolbar edit on v1 records an undo snapshot of v1's HTML.
    const alignRight = container.querySelector<HTMLButtonElement>("button[title='Align right']");
    assert.ok(alignRight, "the floating toolbar should be shown for the focused text layer");
    await act(async () => { alignRight.click(); });

    // The user moves to v2 (for example after a save), whose poster differs.
    poster().innerHTML = '<p class="text" data-layer-id="t1" contenteditable="true">Version two</p>';
    await act(async () => {
      useApp.setState({ conversations: { c1: conversation("v2") } as never });
    });
    await act(async () => {
      window.dispatchEvent(new KeyboardEvent("keydown", { key: "z", metaKey: true }));
    });
    assert.match(poster().textContent ?? "", /Version two/);
    assert.doesNotMatch(poster().textContent ?? "", /Version one/);
  } finally {
    await act(async () => { root.unmount(); });
    container.remove();
    iframe.remove();
  }
});

async function mountLayeredCanvas(layer: Record<string, unknown>) {
  const artifact = {
    artifact_id: "layered-art",
    name: "Layered",
    artifact_type: "poster",
    canvas: { w: 800, h: 600 },
    layers: [{
      layer_id: "t1",
      name: "Bullets",
      kind: "text",
      z_index: 1,
      bbox: { x: 10, y: 10, w: 300, h: 120 },
      ...layer,
    }],
  };
  useApp.setState({
    ui_language: "en",
    selected_layer_ids: [],
    current_conversation_id: "layered",
    conversations: {
      layered: {
        id: "layered",
        title: "Layered",
        created_at: 1,
        updated_at: 1,
        messages: [],
        artifacts: { "layered-art": artifact },
        active_artifact_id: "layered-art",
      },
    } as never,
  });
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => { root.render(React.createElement(Canvas)); });
  return {
    layerEl: () => container.querySelector<HTMLElement>("[data-layer-id='t1']")!,
    unmount: async () => {
      await act(async () => { root.unmount(); });
      container.remove();
    },
  };
}

function metaKey(key: string) {
  return new KeyboardEvent("keydown", { key, metaKey: true, bubbles: true, cancelable: true });
}

test("Cmd+C with chat text selected copies the text, not the selected canvas layers", async () => {
  const mounted = await mountLayeredCanvas({ text: "Hello" });
  let layerCopies = 0;
  const copySelection = useApp.getState().copySelection;
  await act(async () => {
    useApp.setState({ selected_layer_ids: ["t1"], copySelection: () => { layerCopies += 1; } });
  });
  const chat = document.createElement("p");
  chat.textContent = "A chat reply worth copying";
  document.body.appendChild(chat);
  try {
    const range = document.createRange();
    range.selectNodeContents(chat);
    window.getSelection()!.removeAllRanges();
    window.getSelection()!.addRange(range);
    const withText = metaKey("c");
    chat.dispatchEvent(withText);
    assert.equal(layerCopies, 0);
    assert.equal(withText.defaultPrevented, false);

    // Without a text selection the shortcut still copies the layers.
    window.getSelection()!.removeAllRanges();
    const withoutText = metaKey("c");
    document.body.dispatchEvent(withoutText);
    assert.equal(layerCopies, 1);
    assert.equal(withoutText.defaultPrevented, true);
  } finally {
    chat.remove();
    await mounted.unmount();
    useApp.setState({ copySelection });
  }
});

test("a bullet text layer shows its text once after an inline edit", async () => {
  const mounted = await mountLayeredCanvas({ text: "First point\nSecond point", list_style: "bullet" });
  const updateLayer = useApp.getState().updateLayer;
  try {
    await act(async () => {
      useApp.setState({ updateLayer: () => {}, selected_layer_ids: ["t1"] });
    });
    await act(async () => {
      mounted.layerEl().dispatchEvent(new MouseEvent("dblclick", { bubbles: true }));
    });
    assert.equal(mounted.layerEl().getAttribute("contenteditable"), "true");
    await act(async () => {
      mounted.layerEl().dispatchEvent(
        new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }),
      );
    });
    const el = mounted.layerEl();
    assert.equal(el.getAttribute("contenteditable"), "false");
    assert.equal(el.querySelectorAll("li").length, 2);
    assert.equal(el.textContent, "First pointSecond point");
  } finally {
    await mounted.unmount();
    useApp.setState({ updateLayer });
  }
});

test("resolving interrupted delivery requires confirmation and never submits a new job", async () => {
  const original = useApp.getState();
  const originalFetch = globalThis.fetch;
  const originalConfirm = window.confirm;
  const calls: Array<[string, unknown]> = [];
  const refreshed: string[] = [];
  const container = document.createElement("div");
  const root = createRoot(container);
  try {
    useApp.setState({
      ui_language: "en",
      loadRunAttempts: async (run) => { refreshed.push(run); },
    });
    globalThis.fetch = async (url, init) => {
      assert.equal(init?.method, "POST");
      calls.push([String(url), JSON.parse(String(init?.body))]);
      return Response.json({});
    };
    for (const present of [false, true]) {
      await act(async () => {
        root.render(React.createElement(AttemptReconciliation, {
          runId: "run-1", disabled: false,
          selection: {
            candidate_id: "c1", source_attempt: 2, state: "reconciliation_required",
            candidate_sha256: "f".repeat(64), idempotency_key: "original", delivery_present: present,
          },
        }));
      });
      const button = container.querySelector("button")!;
      assert.equal(button.textContent, present ? "Confirm delivery" : "Confirm no delivery");
      window.confirm = () => false;
      await act(async () => { button.click(); });
      assert.deepEqual(calls, []);
      window.confirm = () => true;
      await act(async () => { button.click(); });
      assert.deepEqual(calls.splice(0), [["/api/runs/run-1/attempts/2/reconcile", {
        expected_candidate_sha256: "f".repeat(64),
        idempotency_key: "original",
        decision: present ? "delivered" : "not_delivered",
      }]]);
      assert.deepEqual(refreshed.splice(0), ["run-1"]);
    }
  } finally {
    await act(async () => { root.unmount(); });
    useApp.setState(original);
    globalThis.fetch = originalFetch;
    window.confirm = originalConfirm;
  }
});
