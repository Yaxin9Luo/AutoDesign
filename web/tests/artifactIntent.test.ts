import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

test("client agrees with the server, canvas planner and runtime on the same requests", async () => {
  const vite = await createServer({
    root: fileURLToPath(new URL("..", import.meta.url)),
    server: { middlewareMode: true },
    appType: "custom",
  });
  try {
    const { effectiveArtifactType } = await vite.ssrLoadModule("/src/lib/artifact_intent.ts");
    const fixture = new URL("../../tests/fixtures/artifact_intent.json", import.meta.url);
    for (const [intent, brief, expected] of JSON.parse(readFileSync(fixture, "utf8"))) {
      assert.equal(effectiveArtifactType(intent, brief), expected, brief);
    }
  } finally {
    await vite.close();
  }
});
