import rules from "../../../autodesign/util/artifact_intent.json";
import type { ArtifactType } from "./types";

const directive = new RegExp(rules.directive, "m");
const matcher = (formats: Record<string, string>, prefix = "") => {
  const choices = Object.entries(formats)
    .map(([name, pattern]) => `(?<${name}>${pattern})`)
    .join("|");
  return new RegExp(`(?:${prefix})(?:${choices})`);
};
const matchers = [
  ...rules.outputs.map((prefix) => matcher(rules.formats, prefix)),
  matcher(rules.formats),
  matcher(rules.fallbacks),
];

export function effectiveArtifactType(intent: unknown, brief: string): ArtifactType {
  if (typeof intent === "string" && Object.hasOwn(rules.formats, intent)) {
    return intent as ArtifactType;
  }
  const text = brief.toLowerCase().split(rules.currentRequest).at(-1) ?? "";
  const explicit = directive.exec(text);
  if (explicit) return explicit[1] as ArtifactType;
  const compact = text.trim().replace(/\s+/g, " ");
  for (const pattern of matchers) {
    const match = pattern.exec(compact);
    if (match?.groups) {
      const type = Object.keys(match.groups).find((name) => match.groups?.[name]);
      if (type) return type as ArtifactType;
    }
  }
  return "poster";
}
