import { useEffect, useId, useRef, useState } from "react";

import { fetchProviderModels } from "@/lib/api";
import type { ApiConfig, PipelineModelConfig } from "@/lib/api_settings";
import {
  MODEL_CATALOG, PROVIDERS, invalidEffort, pipelineModels, supportedEfforts, type ModelSpec,
} from "@/lib/catalog";
import { translate } from "@/lib/i18n";
import { customOpenAIBaseUrlError } from "@/lib/settings_validation";
import { useApp } from "@/lib/store";

const control = "mt-1.5 h-9 w-full min-w-0 rounded-md border border-ink-300 bg-paper px-2 font-mono text-[11px] text-ink-900 outline-none transition focus:border-accent disabled:opacity-60";
const note = "mt-1 text-[11px] leading-relaxed text-ink-500";
const warning = "mt-1 text-[11px] leading-relaxed text-amber-900";
const custom = "__custom_model__";

export function ModelField({
  label, value, onChange, models, defaultLabel, recommended, discovered = [], required = false,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  models: ModelSpec[];
  defaultLabel: string;
  recommended?: string;
  discovered?: string[];
  required?: boolean;
}) {
  const language = useApp((s) => s.ui_language);
  const t = (text: string) => translate(language, text);
  const id = useId();
  const [editing, setEditing] = useState(false);
  const catalogIds = new Set(models.map((model) => model.id));
  const available = new Set(discovered);
  const manual = editing || (!!value && !catalogIds.has(value) && !available.has(value));
  const missing = required && !value.trim();
  const remaining = models.filter(({ id }) => !available.has(id));
  const groups = [
    { label: t("From provider"), ids: discovered },
    { label: t("Current"), ids: remaining.filter((model) => !model.legacy).map((model) => model.id) },
    { label: t("Legacy"), ids: remaining.filter((model) => model.legacy).map((model) => model.id) },
  ];

  return (
    <div>
      <label className="field-label block" htmlFor={id}>{label}</label>
      <select
        className={control}
        id={id}
        value={manual ? custom : value}
        aria-invalid={(missing && !manual) || undefined}
        aria-describedby={missing ? id + "-error" : undefined}
        onChange={(event) => {
          const next = event.target.value;
          setEditing(next === custom);
          if (next !== custom) onChange(next);
        }}
      >
        <option value="">{required ? t("Choose a model") : defaultLabel}</option>
        <option value={custom}>{t("Custom model ID")}</option>
        {groups.map((group) => group.ids.length > 0 && (
          <optgroup key={group.label} label={group.label}>
            {group.ids.map((model) => (
              <option key={model} value={model}>
                {model === recommended ? model + " · " + t("Recommended") : model}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
      {manual && (
        <input
          className={control}
          type="text"
          aria-label={label + " · " + t("Custom model ID")}
          placeholder={t("Custom model ID")}
          spellCheck={false}
          autoComplete="off"
          value={value}
          aria-invalid={missing || undefined}
          aria-describedby={missing ? id + "-error" : undefined}
          onChange={(event) => {
            setEditing(true);
            onChange(event.target.value);
          }}
        />
      )}
      {missing && <p role="alert" id={id + "-error"} className={warning}>{t("Select a model for this provider or use automatic routing.")}</p>}
    </div>
  );
}

export function ReasoningField({
  efforts, value, onChange, label,
}: {
  efforts: string[];
  value?: string;
  onChange: (effort?: string) => void;
  label: string;
}) {
  const language = useApp((s) => s.ui_language);
  const t = (text: string) => translate(language, text);
  const id = useId();
  const invalid = invalidEffort(efforts, value);
  return (
    <div>
      <label htmlFor={id} className="field-label block">{label}</label>
      <select
        className={control}
        id={id}
        value={value ?? ""}
        disabled={!efforts.length && !invalid}
        aria-invalid={invalid || undefined}
        aria-describedby={invalid || !efforts.length ? id + "-note" : undefined}
        onChange={(event) => onChange(event.target.value || undefined)}
      >
        <option value="">{t("Automatic")}</option>
        {invalid && <option disabled value={value}>{value}</option>}
        {efforts.map((effort) => <option key={effort} value={effort}>{effort}</option>)}
      </select>
      {invalid ? (
        <p className={warning} role="alert" id={id + "-note"}>
          {t("This effort is unavailable for the selected model. Choose another level or Automatic.")}
        </p>
      ) : !efforts.length && (
        <p className={note} id={id + "-note"}>{t("Choose a model with known reasoning levels to set an effort.")}</p>
      )}
    </div>
  );
}

function HelperModel({
  role, draft, update,
}: {
  role: "text" | "vision";
  draft: ApiConfig;
  update: (patch: Partial<PipelineModelConfig>) => void;
}) {
  const language = useApp((s) => s.ui_language);
  const hosted = useApp((s) => !!s.backend_info?.public_user_isolation);
  const t = (text: string, params?: Record<string, string | number>) => translate(language, text, params);
  const pm = draft.pipeline_models;
  const provider = pm[`${role}_provider`];
  const models = pipelineModels(role, provider);
  const base = provider === "custom_openai" || provider === "anthropic" ? draft.bases[provider] : undefined;
  const key = provider && draft.keys[provider];
  const invalidCustom = provider === "custom_openai"
    && (hosted || !key?.trim() || !base?.trim() || !!customOpenAIBaseUrlError(base));
  const needsKey = provider && provider !== "openrouter" && !key?.trim();
  const [discovered, setDiscovered] = useState<string[]>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const request = useRef<AbortController | null>(null);
  const providerId = useId();

  useEffect(() => {
    setDiscovered(undefined);
    setError("");
    setLoading(false);
    return () => request.current?.abort();
  }, [provider, key, base]);

  const refresh = async () => {
    if (!provider || loading || invalidCustom || needsKey) return;
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setError("");
    try {
      const ids = await fetchProviderModels(provider, draft, controller.signal);
      if (controller.signal.aborted) return;
      // Model-list APIs also return e.g. image generators and text-only IDs.
      // Filter only known mismatches. New IDs remain selectable with Auto effort.
      const excluded = new Set(MODEL_CATALOG.providers[provider]
        .filter((model) => !models.includes(model)).map(({ id }) => id));
      setDiscovered(ids.filter((id) => !excluded.has(id)));
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : String(err));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  };

  return (
    <div className="space-y-3 border-t border-ink-300/60 pt-3">
      <div>
        <label className="field-label block" htmlFor={providerId}>
          {t(role === "text" ? "Text provider" : "Vision provider")}
        </label>
        <div className="flex items-baseline gap-2">
          <select
            id={providerId}
            aria-invalid={invalidCustom || undefined}
            className={control}
            value={provider ?? ""}
            onChange={(event) => update({ [`${role}_provider`]: event.target.value || undefined })}
          >
            <option value="">{t("Automatic")}</option>
            {PROVIDERS.map((p) => (
              <option key={p.id} value={p.id} disabled={hosted && p.id === "custom_openai"}>{p.name}</option>
            ))}
          </select>
          {provider && (
            <button
              type="button"
              disabled={!!needsKey || loading || invalidCustom}
              className="shrink-0 rounded-md border border-ink-300 px-2 py-2 text-[11px] font-medium text-accent-deep hover:border-accent disabled:opacity-50"
              onClick={() => void refresh()}
            >
              {loading ? t("Refreshing…") : t("Refresh models")}
            </button>
          )}
        </div>
        {invalidCustom && <p role="alert" className={warning}>{t(hosted ? "Custom endpoints are only available on a local server." : "Enter the custom API key and a valid Base URL first.")}</p>}
        {needsKey && !invalidCustom && <p className={note}>{t("Enter this provider’s API key to refresh its models.")}</p>}
        {error && <p role="alert" className={warning}>{t("Could not refresh models. {error}", { error })}</p>}
        {discovered && <p role="status" className={note}>
          {t("Loaded {count} models. Check capabilities before use.", { count: discovered.length })}
        </p>}
      </div>
      <div>
        <ModelField
          label={t(role === "text" ? "Text model" : "Vision model")}
          value={pm[role] ?? ""}
          onChange={(value) => update({ [role]: value })}
          models={models}
          discovered={discovered}
          required={!!provider}
          defaultLabel={t("Server default")}
          recommended={MODEL_CATALOG.defaults.helper}
        />
        <p className={note}>{t(role === "text"
          ? "enhancer · claim graph · outline · paper memory · composer"
          : "ingest · critic — must be able to read images")}</p>
      </div>
      <ReasoningField
        label={t(role === "text" ? "Text reasoning effort" : "Vision reasoning effort")}
        efforts={supportedEfforts(models, pm[role])}
        value={pm[`${role}_reasoning_effort`]}
        onChange={(value) => update({ [`${role}_reasoning_effort`]: value })}
      />
    </div>
  );
}

export function PipelineModelsCard({
  draft, setDraft,
}: {
  draft: ApiConfig;
  setDraft: (next: ApiConfig) => void;
}) {
  const language = useApp((s) => s.ui_language);
  const t = (text: string, params?: Record<string, string | number>) => translate(language, text, params);
  const update = (patch: Partial<PipelineModelConfig>) =>
    setDraft({ ...draft, pipeline_models: { ...draft.pipeline_models, ...patch } });
  return (
    <div className="space-y-4 rounded-md border border-ink-300/70 bg-surface-raised p-4">
      <div>
        <h3 className="font-display text-[16px] text-ink-900">{t("Pipeline models")}</h3>
        <p className={note}>{t("These settings apply only to helper agents. Select a provider to refresh its model list.")}</p>
      </div>
      <HelperModel role="text" draft={draft} update={update} />
      <HelperModel role="vision" draft={draft} update={update} />
      <div className="border-t border-ink-300/60 pt-3">
        <ModelField
          label={t("Image model")}
          value={draft.pipeline_models.image ?? ""}
          onChange={(image) => update({ image })}
          models={pipelineModels("image")}
          defaultLabel={t("Server default")}
          recommended={MODEL_CATALOG.defaults.image}
        />
      </div>
    </div>
  );
}
