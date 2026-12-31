/** Shared settings validation for the framed and loopback editors. */
import { applySettingsOperation, checkReply, draftChanges, ownerOf, validBaseOutput } from "./hosted-model.js";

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

export function operationsFor(log, origins, owner) {
  return (log || []).filter((operation) => ownerOf(operation, origins) === owner);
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
  const origins = state.effective.origins;
  const load = checkReply("load", await host.request("load", {}));
  if (state.store !== store) return;
  const live = draftNow();
  const baseOps = operationsFor(live.log, origins, "base");
  const myCiOps = operationsFor(live.log, origins, "my-ci");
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
    const log = retainBase ? [...baseOps] : [];
    if (retainSettings) {
      // The current pipeline is a snapshot, not an instruction to append slots
      // already included in the acknowledged version.
      if (keep === "my-ci") log.push(...myCiOps);
      else {
        log.push({ kind: "template.apply", local: true, pipeline: live.pipeline });
        for (const [path, value] of Object.entries(live.settings)) {
          if (JSON.stringify(value) !== JSON.stringify(load.settings[path])) {
            log.push({ kind: "settings.set", path, value });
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
