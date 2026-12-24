/** Shared settings validation for the framed and loopback editors. */
import { applySettingsOperation } from "./hosted-model.js";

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
