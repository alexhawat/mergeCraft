/**
 * Append-only extension points. A later plan adds one entry to an array here
 * instead of editing `pages/pipeline.js`, which keeps that page a merge
 * hotspot of one line per feature.
 *
 * `toolbar` entries: `{id, label, onClick(context)}` or `{id, label, href(context)}`,
 * optionally `disabled(context)` returning `false` or a reason string.
 * `inspectorSections` entries: `{id, render(container, context)}`.
 * `saveSections` entries: `{id, render(container, context)}`, drawn on the save
 * page between the targets and the primary button.
 * `stagePanels` entries: `{stage, load(context)}`.
 */

import { credentialsInspectorSection, credentialsSaveSection } from "./credentials.js";
import { stagePanelEntries } from "./stages.js";
import { openApplyTemplate } from "./pages/library.js";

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
    id: "apply-template",
    label: "Apply template",
    onClick: (context) => {
      void openApplyTemplate(context);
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
  {
    id: "dry-run",
    label: "Dry-run",
    href: (context) => `#/dryrun/${context.workspaceId}`,
  },
  {
    id: "review-and-save",
    label: "Review and save",
    href: (context) => `#/save/${context.workspaceId}`,
  },
];

export const inspectorSections = [credentialsInspectorSection];

export const stagePanels = [...stagePanelEntries];

export const saveSections = [credentialsSaveSection];
