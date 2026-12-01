import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { Window } from "happy-dom";
import React, { act } from "react";
import { createServer } from "vite";

import type { HtmlLayoutPatch } from "../src/lib/types.ts";

const window = new Window({ url: "http://localhost/" });
Object.assign(globalThis, {
  window,
  document: window.document,
  Node: window.Node,
  HTMLElement: window.HTMLElement,
  Event: window.Event,
  MouseEvent: window.MouseEvent,
  KeyboardEvent: window.KeyboardEvent,
  ResizeObserver: window.ResizeObserver,
  CSS: window.CSS,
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
const { useApp } = await vite.ssrLoadModule("/src/lib/store.ts") as
  typeof import("../src/lib/store.ts");
await vite.close();

function posterFrame(html: string): HTMLIFrameElement {
  const frameWindow = new Window({ url: "http://localhost/poster" });
  frameWindow.document.write(html);
  return { contentDocument: frameWindow.document } as unknown as HTMLIFrameElement;
}

function setColor(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new window.Event("input", { bubbles: true }) as unknown as Event);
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
    await act(async () => { iframe.dispatchEvent(new window.Event("load")); });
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
      window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "z", metaKey: true }));
    });
    assert.match(poster().textContent ?? "", /Version two/);
    assert.doesNotMatch(poster().textContent ?? "", /Version one/);
  } finally {
    await act(async () => { root.unmount(); });
    container.remove();
    iframe.remove();
  }
});
