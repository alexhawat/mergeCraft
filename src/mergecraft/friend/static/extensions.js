/**
 * Append-only extension points. A later plan adds one entry to an array here
 * instead of editing `pages/pipeline.js`, which keeps that page a merge
 * hotspot of one line per feature.
 *
 * `toolbar` entries: `{id, label, onClick(context)}` or `{id, label, href(context)}`,
 * optionally `disabled(context)` returning `false` or a reason string.
 * `inspectorSections` entries: `{id, render(container, context)}`.
 * `stagePanels` entries: `{stage, load(context)}`.
 */

import { stagePanelEntries } from "./stages.js";

export const toolbar = [
  {
    id: "add-reviewer",
    label: "+ Reviewer",
    onClick: (context) => {
      context.edit({ kind: "agent.create", name: null, role: "reviewer" });
    },
  },
  {
    id: "add-lens",
    label: "+ Lens",
    onClick: (context) => {
      context.openLensDialog();
    },
  },
  {
    id: "undo",
    label: "Undo",
    disabled: (context) =>
      context.store.index === 0 ? "There is nothing older to restore" : false,
    onClick: (context) => {
      context.undo();
    },
  },
  {
    id: "redo",
    label: "Redo",
    disabled: (context) =>
      context.store.index >= context.store.history.length - 1
        ? "There is nothing newer to restore"
        : false,
    onClick: (context) => {
      context.redo();
    },
  },
];

export const inspectorSections = [];

export const stagePanels = [...stagePanelEntries];
