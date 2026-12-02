import type { Artifact, Conversation, Message } from "./types";

export interface ArtifactValidationState {
  label: string;
  detail: string;
  tone: "ok" | "warning" | "running" | "neutral";
}

export function artifactMessage(
  conversation: Conversation | undefined,
  artifact_id: string | undefined,
): Message | undefined {
  if (!conversation || !artifact_id) return undefined;
  return conversation.messages.find((m) => m.artifact_id === artifact_id);
}

export function artifactValidationState(
  artifact: Artifact | undefined,
  message: Message | undefined,
): ArtifactValidationState {
  if (!artifact) {
    return { label: "No artifact", detail: "Waiting", tone: "neutral" };
  }
  if (message?.status === "streaming") {
    return { label: "Running", detail: "Generation in progress", tone: "running" };
  }
  if (!message) {
    return { label: "Imported", detail: "Review available", tone: "neutral" };
  }
  return { label: "Validated", detail: "Final artifact ready", tone: "ok" };
}
