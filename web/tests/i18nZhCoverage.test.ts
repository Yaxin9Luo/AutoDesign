import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const srcDir = fileURLToPath(new URL("../src", import.meta.url));
const i18nSource = readFileSync(join(srcDir, "lib/i18n.ts"), "utf8");

function zhKeys(): Set<string> {
  const start = i18nSource.indexOf("const ZH: Record<string, string> = {");
  const end = i18nSource.indexOf("\n};", start);
  const body = i18nSource.slice(start, end);
  return new Set(
    [...body.matchAll(/^  ("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*:/gm)].map((match) => literal(match[1]!)),
  );
}

function literal(raw: string): string {
  return raw.startsWith('"') ? JSON.parse(raw) as string : raw.slice(1, -1).replace(/\\'/g, "'");
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return sourceFiles(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

test("every literal UI string passed to t() or translate() has a Chinese entry", () => {
  const zh = zhKeys();
  const call = /\b(?:t|translate\(\s*[\w.]+\s*,)\s*\(?\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')/g;
  const missing: string[] = [];
  for (const file of sourceFiles(srcDir)) {
    if (file.endsWith(join("lib", "i18n.ts"))) continue;
    for (const match of readFileSync(file, "utf8").matchAll(call)) {
      const key = literal(match[1]!);
      if (!zh.has(key)) missing.push(`${key}  (${file.slice(srcDir.length + 1)})`);
    }
  }
  assert.deepEqual(missing, []);
});

test("every language name in the language menu has a Chinese entry", () => {
  const zh = zhKeys();
  const labels = [...i18nSource.matchAll(/\{ id: "\w+", label: "([^"]+)"/g)].map((match) => match[1]!);
  assert.equal(labels.length, 9);
  assert.deepEqual(labels.filter((label) => !zh.has(label)), []);
});
