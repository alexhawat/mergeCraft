/** Shared settings validation for the framed and loopback editors. */
import { applySettingsOperation, checkReply, draftChanges, toShape2, validBaseOutput } from "./hosted-model.js";

export async function validateSetting({ state, host, commit, draw, sendDirty }, path, value) {
  const operation = { kind: "settings.set", path, value };
  const entry = { path, value };
  state.settingEdits.set(path, entry);
  sendDirty();
  // A correction supersedes this attempt. Concurrent edits to other fields
  // require validating the combined document before committing it.
  while (state.settingEdits.get(path) === entry) {
    const settings = state.store.current().settings;
    const candidate = applySettingsOperation(settings, operation);
    try {
      await host.request("compute", {
        name: "stage-parse",
        body: { stage: "my-ci", text: JSON.stringify(candidate) },
      });
      if (state.settingEdits.get(path) !== entry) return;
      if (settings !== state.store.current().settings) continue;
      state.settingEdits.delete(path);
      commit({ settings: candidate }, [operation]);
    } catch (error) {
      if (state.settingEdits.get(path) !== entry) return;
      if (settings !== state.store.current().settings) continue;
      const kept = JSON.stringify(settings[path] ?? null);
      entry.message = `${error.message}. The draft keeps ${kept}.`;
      await draw();
      return;
    }
  }
}

// Keep the destination with each history entry. A managed reviewer can later
// hide a base binding of the same name without changing the original edit.
export function operationsFor(log, owner) {
  return log.filter((entry) => entry.owner === owner).map((entry) => entry.operation);
}

export function commitDraft(state, next, operations) {
  const draft = state.store.current();
  const owner = next.baseText === undefined ? "my-ci" : "base";
  state.store.push({
    ...draft, ...next,
    log: [...draft.log, ...operations.map((operation) => ({ owner, operation }))],
  });
  syncDraft(state);
}

// A rejection belongs to one field of one slot. Never carry it over to
// a replacement that happens to occupy the same position in the editor.
export function syncDraft(state) {
  const before = state.draft;
  const after = state.store.current();
  state.draft = after;
  if (!state.modelEdits.size && !state.baseEdits.size) return;

  // A group reset removes entries from the middle of the combined log.
  // Within each destination undo and redo still add or drop a suffix.
  const changes = (owner) => {
    const oldOps = operationsFor(before.log, owner);
    const newOps = operationsFor(after.log, owner);
    return oldOps.length > newOps.length
      ? oldOps.slice(newOps.length) : newOps.slice(oldOps.length);
  };
  const managed = changes("my-ci");
  const replaced = managed.some((op) => op.kind === "template.apply" && !op.insert);
  const reviewers = toShape2(after.pipeline);
  for (const [key, edit] of state.modelEdits) {
    if (edit.owner !== "my-ci") continue;
    const slot = reviewers.find((item) => item.name === edit.name)?.chain[edit.index];
    const shifted = managed.some((op) => op.reviewer === edit.name && (
      (op.kind === "slot.remove" && op.index <= edit.index) ||
      (op.kind === "slot.move" && edit.index >= Math.min(op.from, op.to) &&
        edit.index <= Math.max(op.from, op.to))
    ));
    if (replaced || shifted || !slot || slot.model !== edit.model) state.modelEdits.delete(key);
  }

  for (const operation of changes("base")) {
    const { kind, name } = operation;
    const removed = kind === "agent.delete" || kind === "agent.rename";
    if (!removed && !["chain.assign", "chain.move", "chain.remove"].includes(kind)) continue;
    const affected = (agent, index) => {
      if (agent !== name && !(kind === "agent.rename" && agent === operation.to)) return false;
      if (removed) return true;
      if (kind === "chain.move") {
        const from = Number(operation.from.slice(1));
        const to = Number(operation.to.slice(1));
        return index >= Math.min(from, to) && index <= Math.max(from, to);
      }
      const slot = Number(operation.slot.slice(1));
      return kind === "chain.remove" ? index >= slot : index === slot;
    };
    for (const [key, edit] of state.modelEdits) {
      if (edit.owner === "base" && affected(edit.name, edit.index)) state.modelEdits.delete(key);
    }
    for (const [key, entry] of state.baseEdits) {
      const [pending] = entry.operations;
      if (affected(pending.name, Number(pending.slot?.slice(1)))) state.baseEdits.delete(key);
    }
  }
}

// Only the latest request for a field can update it. Independent additions
// (for example two lens agents) must never cancel one another.
export function baseEditKey(op) {
  if (op.path || op.field || ["agent.rename", "chain.assign", "skipPaths.set"].includes(op.kind)) {
    return JSON.stringify([op.kind, op.path, op.name, op.field, op.slot]);
  }
  return Symbol(op.kind);
}

export async function validateBase({ state, host, commit, draw, sendDirty }, operations) {
  const draftNow = () => state.store.current();
  const [op] = operations;
  const key = baseEditKey(op);
  const entry = { operations, path: op.path || op.name || op.kind };
  state.baseEdits.set(key, entry);
  sendDirty();
  // Rebuild from the loaded text so Reset compares against the same YAML
  // as Review. A correction supersedes the older request for that field.
  while (state.baseEdits.get(key) === entry) {
    const draft = draftNow();
    const previous = operationsFor(draft.log, "base");
    try {
      const answer = await host.request("compute", {
        name: "edit",
        body: { configText: state.loadBaseText, operations: [...previous, ...operations] },
      });
      if (state.baseEdits.get(key) !== entry) return;
      if (draft !== draftNow()) continue;
      if (!validBaseOutput(answer, state.loadBaseText, Boolean(state.requireBaseDiff))) {
        throw new Error("The base edit did not return consistent configuration text and diff.");
      }
      state.baseEdits.delete(key);
      commit({ baseText: answer.configText }, operations);
    } catch (error) {
      if (state.baseEdits.get(key) !== entry) return;
      if (draft !== draftNow()) continue;
      entry.message = error.message;
      state.message = error.message;
      await draw();
      return;
    }
  }
}

/**
 * Reload after a save and keep the other group's edits, then draw. A
 * re-application the compute API refuses is shown with its message.
 */
export async function reconcileSave({
  state, host, applyLoad, sendDirty, refresh, draw,
}, keep, submitted) {
  const draftNow = () => state.store.current();
  const store = state.store;
  const load = checkReply("load", await host.request("load", {}));
  if (state.store !== store) return;
  const live = draftNow();
  const baseOps = operationsFor(live.log, "base");
  const newerSettings = draftChanges(live, submitted).myCi;
  const changes = draftChanges(live, store.original);
  if (
    (keep === "my-ci" && changes.myCi && load.revision !== state.revision) ||
    (keep === "base" && newerSettings && load.revision !== state.revision)
  ) {
    state.banner = "my-ci's stored data changed elsewhere";
    state.needsReload = true;
    await draw();
    return;
  }
  const retainSettings = keep === "my-ci" ? changes.myCi : newerSettings;
  const retainBase = keep === "base" ? changes.base : live.baseText !== submitted.baseText;

  // Prepare the replay before replacing history. A rejected edit must leave the
  // original draft available, and a late answer cannot replace a newer draft.
  let baseText = load.baseText;
  if (retainBase) {
    const answer = await host.request("compute", {
      name: "edit",
      body: { configText: load.baseText, operations: baseOps },
    });
    if (state.store !== store) return;
    if (draftNow() !== live || !validBaseOutput(answer, load.baseText, Boolean(state.requireBaseDiff)) ||
        (load.baseText === state.loadBaseText && answer.configText !== live.baseText)) {
      state.banner = "Could not reproduce your draft after saving. Review it before reloading.";
      state.needsReload = true;
      await draw();
      return;
    }
    baseText = answer.configText;
  }
  state.banner = null;
  state.needsReload = false;
  applyLoad(load, { preserveEdits: true });
  if (retainSettings || retainBase) {
    const log = retainBase ? live.log.filter((entry) => entry.owner === "base") : [];
    if (retainSettings) {
      // The current pipeline is a snapshot, not an instruction to append slots
      // already included in the acknowledged version.
      if (keep === "my-ci") log.push(...live.log.filter((entry) => entry.owner === "my-ci"));
      else {
        log.push({ owner: "my-ci", operation: { kind: "template.apply", local: true, pipeline: live.pipeline } });
        for (const [path, value] of Object.entries(live.settings)) {
          if (JSON.stringify(value) !== JSON.stringify(load.settings[path])) {
            log.push({ owner: "my-ci", operation: { kind: "settings.set", path, value } });
          }
        }
      }
    }
    state.store.push({
      ...state.draft,
      baseText,
      ...(retainSettings ? { settings: live.settings, pipeline: live.pipeline } : {}),
      log,
    });
    state.draft = draftNow();
  }
  sendDirty();
  await refresh();
}
