/**
 * Pure helpers on the pipeline document. No DOM access, no validity rules.
 */
export function clone(value) {
  return JSON.parse(JSON.stringify(value));
}
