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

const NATIVE = {
  openai: ["codex", "agents-sdk", "opencode"],
  anthropic: ["claude", "opencode"],
  google: ["gemini"],
  cursor: ["cursor"],
};

function field(parent, tag, name) {
  const wrapper = element("label", "field-label", name);
  const input = element(tag);
  input.setAttribute("aria-label", name);
  wrapper.appendChild(input);
  parent.appendChild(wrapper);
  return input;
}

function registrationPanel(root, registered) {
  const panel = element("details", "registration");
  const heading = element("summary", null, "Registration guide");
  explain(heading, "registration", "Registration guide", {
    text: "Review provider and model details without editing the slot or the registry.",
  });
  panel.appendChild(heading);
  const label = field(panel, "input", "Provider label");
  const harness = field(panel, "select", "Harness");
  const id = field(panel, "input", "Model ID");
  const summary = element("p", "muted");
  summary.setAttribute("aria-live", "polite");
  panel.appendChild(summary);
  root.appendChild(panel);
  const review = () => {
    const name = label.value.trim().toLowerCase();
    const entry = registered.get(name);
    const adapters = Object.hasOwn(NATIVE, name) ? NATIVE[name] : ["opencode"];
    const previous = harness.value;
    harness.replaceChildren(...adapters.map((key) => option(key, key)));
    harness.value = adapters.includes(previous) ? previous : adapters[0];
    harness.disabled = Boolean(entry);
    const modelId = id.value.trim();
    const slug = name + "/" + modelId;
    summary.textContent = !name || !modelId ? "Enter the provider label and the model ID without its provider prefix." :
      slug + " · " + (entry?.harness || harness.value) + " · " +
      (entry?.models?.includes(slug) ? "Already registered." :
        entry ? "Register this model on the existing provider." : "Register the provider and model in the trusted base configuration.");
  };
  label.addEventListener("input", review);
  id.addEventListener("input", review);
  harness.addEventListener("change", review);
  review();
  explain(label, "registration.provider", "Provider label", {
    text: "Use the provider part of the ID, for example studio in studio/Review-V2.",
  });
  explain(harness, "registration.harness", "Harness", {
    text: "Choose the adapter that runs the model. Existing providers keep their registered harness.",
    choice: (key) => key === "opencode" ? "OpenCode for an OpenAI-compatible endpoint." :
      key === "agents-sdk" ? "OpenAI Agents SDK with API key." : "Use the " + key + " CLI.",
  });
  explain(id, "registration.model", "Model ID", {
    text: "Use the exact case of the provider's model ID, for example Review-V2.",
  });
  return (name, modelId = "") => {
    if (name) label.value = name;
    if (modelId) id.value = modelId;
    panel.open = true;
    review();
  };
}

function metadata(entry) {
  const price = entry?.freeTier ? "Catalog lists a free tier. Other pricing unknown." : "Pricing unknown.";
  return "Catalog: " + price + " Capabilities and limits unknown.";
}

export function modelPicker(catalog, current, onPick, { base = false, label = "Model", manualLabel = "Other model" } = {}) {
  const root = element("div", "model-picker");
  const choices = modelChoices(catalog);
  const unlisted = current && !choices.has(current);
  if (unlisted) {
    choices.set(current, { slug: current, provider: current.split("/")[0] });
  }
  const registered = new Map(
    (catalog?.providers || []).map((entry) => [entry.label.toLowerCase(), entry]),
  );
  const providerFilter = field(root, "input", "Search providers");
  providerFilter.type = "search";
  const provider = field(root, "select", "Provider");
  const filter = field(root, "input", "Find provider or model");
  filter.type = "search";
  const model = field(root, "select", label);
  const manual = field(root, "input", manualLabel);
  manual.placeholder = "provider/model";
  manual.type = "text";
  const status = element("p", "muted");
  status.setAttribute("role", "status");
  root.appendChild(status);
  const providers = new Set([...registered.keys(), ...Array.from(choices.values(), (m) => m.provider)]);
  const guide = registrationPanel(root, registered);
  const facts = element("p", "muted", metadata(choices.get(current)));
  root.appendChild(facts);
  const filterProviders = () => {
    const selected = provider.value;
    const query = providerFilter.value.trim().toLowerCase();
    const matches = [...providers].filter((name) => name.toLowerCase().includes(query));
    provider.replaceChildren(option("", matches.length ? "All providers" : "No matching providers"));
    for (const name of matches) provider.appendChild(option(name, name));
    provider.appendChild(option("*", "Other provider"));
    provider.value = matches.includes(selected) ? selected : "";
  };
  filterProviders();
  providerFilter.addEventListener("input", () => {
    filterProviders();
    populate();
  });
  explain(providerFilter, "provider.search", "Search providers", {
    text: "Filter provider labels independently of the model search. Clear to see all providers.",
  });
  explain(filter, "model.search", "Find provider or model");
  explain(manual, "model.manual", manualLabel);
  explain(provider, "provider", "Provider", { choice: (name) => {
    if (!name) return "Show models from every provider.";
    if (name === "*") return "Open the registration guide. No provider is registered by the editor.";
    const entry = registered.get(name);
    return "Show " + name + " models. " + (entry?.harness ? "Harness: " + entry.harness : "Harness information unavailable.");
  } });
  const unavailable = (name) => {
    const adapter = registered.get(name)?.harness;
    return adapter && !HARNESSES.has(adapter);
  };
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
    else if (unlisted && model.value === current) status.textContent = current + " is not listed in this catalog. The current slot is unchanged.";
    else if (!choices.size) status.textContent = "No catalog entries. Enter a provider/model ID.";
    else if (!rows.length) status.textContent = "No matching models. Change the filter or enter an ID.";
    else if (unavailable(provider.value || choices.get(current)?.provider)) {
      status.textContent = "Registered but unavailable. Unsupported harness for this provider.";
    }
    else status.textContent = current ? `Current model: ${current}` : "Choose a model or enter its full ID.";
  };
  const choose = (slug) => {
    manual.setCustomValidity?.("");
    if (!slug || slug === "*") {
      if (slug === "*") guide(provider.value === "*" ? "" : provider.value);
      manual.focus?.();
      return;
    }
    const name = slug.split("/")[0];
    const modelId = slug.slice(name.length + 1);
    if (slug.length > 180 || !/^[a-z0-9][a-z0-9_-]*\/[A-Za-z0-9][A-Za-z0-9._:/-]*$/.test(slug)) {
      status.textContent = "Enter a provider/model ID of at most 180 characters.";
    } else if (base && !catalog) {
      status.textContent = "Catalog unavailable. Refresh before choosing a base model.";
    } else if (unavailable(name)) {
      status.textContent = "Unsupported harness. Configure a supported harness in the base configuration.";
    } else if (catalog && !registered.has(name) && !BUILT_INS.has(name) && !choices.has(slug)) {
      guide(name, modelId);
      status.textContent = `Register provider ${name} in the trusted base configuration first.`;
    } else if (base && (!choices.has(slug) || (unlisted && slug === current))) {
      guide(name, modelId);
      status.textContent = "Model " + slug + " is not registered. Review the registration guide.";
    } else {
      facts.textContent = metadata(choices.get(slug));
      onPick(slug);
      return;
    }
    manual.setCustomValidity?.(status.textContent);
    model.value = current;
  };
  filter.addEventListener("input", populate);
  provider.addEventListener("change", () => {
    populate();
    if (provider.value === "*") guide("");
  });
  model.addEventListener("change", () => choose(model.value));
  manual.addEventListener("change", () => choose(manual.value.trim()));
  populate();
  explain(model, "model", label, { choice: (slug) => {
    if (!slug) return "Choose a model or enter the full ID manually.";
    if (slug === "*") return "Move to the manual ID field without changing the model.";
    const entry = choices.get(slug);
    const tier = metadata(entry);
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
