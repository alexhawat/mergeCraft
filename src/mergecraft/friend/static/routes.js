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
  {
    path: "/dryrun/:workspace",
    module: "pages/dryrun.js",
    title: "Dry-run",
    nav: true,
  },
  {
    path: "/repos",
    module: "pages/repos.js",
    title: "Repositories",
    nav: true,
  },
  {
    path: "/library",
    module: "pages/library.js",
    title: "Library",
    nav: true,
  },
  {
    path: "/decisions",
    module: "pages/decisions.js",
    title: "Needs a decision",
    nav: true,
  },
  {
    path: "/save/:workspace",
    module: "pages/save.js",
    title: "Review and save",
    nav: false,
  },
  {
    path: "/my-ci/:owner/:name",
    module: "pages/my-ci.js",
    title: "my-ci",
    nav: false,
  },
];
