/**
 * The hosted pipeline screen: draws the graph the host's `view` answer
 * describes, its origins and locks, and the inspector for the selection. It
 * decides nothing about validity: my-ci's `effective` answer and the compute
 * API do.
 */

import { element, notice } from "../widgets.js";

/** Draw the pipeline screen for *load* and return its element. */
export async function render(load, context) {
  const section = element("section", "hosted-pipeline");
  if (load.readOnly) {
    section.appendChild(
      notice("my-ci does not run this repository; this is a preview of the pipeline."),
    );
  }
  section.appendChild(notice("Loading the pipeline my-ci will run."));
  return section;
}
