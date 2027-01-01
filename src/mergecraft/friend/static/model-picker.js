/** A filter changes only the visible catalog. Only choosing an ID edits the slot. */
import { element, explain } from "./widgets.js";

// Built-in adapters from my-ci's review_pipeline.BUILTIN_KEYS. A repository
// may also register providers in its trusted base document.
const BUILT_INS = new Set(["openai", "anthropic", "google", "cursor", "opencode", "opencode-go"]);
const HARNESSES = new Set(["agents-sdk", "opencode", "codex", "claude", "gemini", "cursor"]);

export function modelChoices(catalog) {
  const choices = new Map();
  for (const model of catalog?.models || []) choices.set(model.slug, model);
  for (const entry of catalog?.providers || []) {
    for (const slug of entry.models || []) {
      if (!choices.has(slug)) choices.set(slug, { slug, provider: entry.label.toLowerCase() });
    }
  }
  return choices;
}

function option(value, text) {
  const node = element("option", null, text);
  node.value = value;
  return node;
}

export function modelPicker(catalog, current, onPick, { base = false, label = "Model", manualLabel = "Other model" } = {}) {
  const root = element("div", "model-picker");
  const choices = modelChoices(catalog);
  if (current && !choices.has(current)) {
    choices.set(current, { slug: current, provider: current.split("/")[0] });
  }
  const registered = new Map(
    (catalog?.providers || []).map((entry) => [entry.label.toLowerCase(), entry]),
  );
  const field = (tag, name) => {
    const wrapper = element("label", "field-label", name);
    const input = element(tag);
    input.setAttribute("aria-label", name);
    wrapper.appendChild(input);
    root.appendChild(wrapper);
    return input;
  };
  const filter = field("input", "Find provider or model");
  filter.type = "search";
  const provider = field("select", "Provider");
  const model = field("select", label);
  const manual = field("input", manualLabel);
  manual.placeholder = "provider/model";
  manual.type = "text";
  const status = element("p", "muted");
  status.setAttribute("role", "status");
  root.appendChild(status);
  const providers = new Set([...registered.keys(), ...Array.from(choices.values(), (m) => m.provider)]);
  provider.appendChild(option("", "All providers"));
  for (const name of providers) provider.appendChild(option(name, name));
  provider.appendChild(option("*", "Other provider"));
  provider.value = "";
  explain(filter, "model.search", "Find provider or model");
  explain(manual, "model.manual", manualLabel);
  explain(provider, "provider", "Provider", { choice: (name) => {
    if (!name) return "Show models from every provider.";
    if (name === "*") return "Enter a full model ID manually. This does not register a provider.";
    const entry = registered.get(name);
    return "Show " + name + " models. " + (entry?.harness ? "Harness: " + entry.harness : "Harness information unavailable.");
  } });
  const populate = () => {
    const query = filter.value.trim().toLowerCase();
    const rows = Array.from(choices.values()).filter((row) =>
      (!provider.value || provider.value === row.provider) &&
      (row.slug.toLowerCase().includes(query) || row.provider.toLowerCase().includes(query)),
    );
    model.replaceChildren(option("", "Choose a model"));
    for (const row of rows) {
      model.appendChild(option(row.slug, row.freeTier ? `${row.slug} · free tier` : row.slug));
    }
    model.appendChild(option("*", "Other model"));
    model.value = rows.some((row) => row.slug === current) ? current : "";
    if (!catalog) status.textContent = "Catalog unavailable. Enter a supported provider/model ID.";
    else if (!choices.size) status.textContent = "No catalog entries. Enter a provider/model ID.";
    else if (!rows.length) status.textContent = "No matching models. Change the filter or enter an ID.";
    else status.textContent = current ? `Current model: ${current}` : "Choose a model or enter its full ID.";
  };
  const choose = (slug) => {
    manual.setCustomValidity?.("");
    if (!slug || slug === "*") {
      manual.focus?.();
      return;
    }
    const name = slug.split("/")[0];
    const harness = registered.get(name)?.harness;
    if (slug.length > 180 || !/^[a-z0-9][a-z0-9_-]*\/[A-Za-z0-9][A-Za-z0-9._:/-]*$/.test(slug)) {
      status.textContent = "Enter a provider/model ID of at most 180 characters.";
    } else if (harness && !HARNESSES.has(harness)) {
      status.textContent = "Unsupported harness. Configure a supported harness in the base configuration.";
    } else if (!base && catalog && !registered.has(name) && !BUILT_INS.has(name)) {
      status.textContent = `Register provider ${name} in the trusted base configuration first.`;
    } else {
      onPick(slug);
      return;
    }
    manual.setCustomValidity?.(status.textContent);
    model.value = current;
  };
  filter.addEventListener("input", populate);
  provider.addEventListener("change", () => {
    populate();
    if (provider.value === "*") manual.focus?.();
  });
  model.addEventListener("change", () => choose(model.value));
  manual.addEventListener("change", () => choose(manual.value.trim()));
  populate();
  explain(model, "model", label, { choice: (slug) => {
    if (!slug) return "Choose a model or enter the full ID manually.";
    if (slug === "*") return "Move to the manual ID field without changing the model.";
    const entry = choices.get(slug);
    const tier = entry?.freeTier === true ? "Catalog lists a free tier." : "No free tier confirmed.";
    return (entry?.provider || "Unknown provider") + " · " + slug + ". " + tier +
      (base ? " Requires a registered base model." : " Check the my-ci credential for this slot.");
  } });
  return root;
}

/** A new slot is only committed when the whole form is confirmed. */
export function addModelField(form, catalog) {
  const picker = modelPicker(catalog, "", (slug) => {
    input.value = slug;
  }, { label: "Catalog model", manualLabel: "Model" });
  const input = picker.querySelector('[aria-label="Model"]');
  form.appendChild(picker);
  return input;
}
