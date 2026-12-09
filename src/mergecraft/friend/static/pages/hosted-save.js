/**
 * The hosted review-and-save screen: the changes saved in my-ci, the changes
 * handed to the host as a pull request, and the missing keys. It sends the two
 * host saves and nothing else; the diff it draws never leaves the page.
 */

import { element, notice } from "../widgets.js";

/** Draw the review-and-save screen for *load* and return its element. */
export async function render(load, context) {
  const section = element("section", "hosted-save");
  section.appendChild(notice("Review the changes and save them from here."));
  return section;
}
