import assert from "node:assert/strict";
import test from "node:test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  server: { middlewareMode: true },
  appType: "custom",
});
const { translate } =
  await vite.ssrLoadModule("/src/lib/i18n.ts") as
    typeof import("../src/lib/i18n.ts");
await vite.close();

test("delete-conversation confirm reads as a sentence in every language", () => {
  const sidebar = readFileSync(
    fileURLToPath(new URL("../src/components/HistorySidebar.tsx", import.meta.url)),
    "utf8",
  );
  const key = 'Delete "{title}"?';
  assert.ok(sidebar.includes(`translate(language, '${key}'`));

  assert.equal(translate("en", key, { title: "Poster v2" }), 'Delete "Poster v2"?');
  assert.equal(translate("zh", key, { title: "Poster v2" }), "删除「Poster v2」这段对话？");
  // Languages without their own entry fall back to the English sentence.
  assert.equal(translate("fr", key, { title: "Poster v2" }), 'Delete "Poster v2"?');
});
