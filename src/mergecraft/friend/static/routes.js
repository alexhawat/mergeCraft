/**
 * The route table. Append-only: each plan adds one entry and one page module.
 */
export const ROUTES = [
  {
    path: "/pipeline/:workspace",
    module: "pages/pipeline.js",
    title: "Pipeline",
    nav: true,
  },
];
