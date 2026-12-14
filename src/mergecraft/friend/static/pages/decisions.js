/**
 * Needs a decision: ranked pull requests waiting on a human (read-only).
 */

import {
  formatAgeSeconds,
  rankDecisionItems,
  rankExplanation,
} from "../decisions-rank.js";

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined) {
    node.textContent = text;
  }
  return node;
}

function notice(text) {
  return element("p", "notice", text);
}

export async function render({ api, session }) {
  const section = element("section");
  const head = element("div", "card page-head");
  head.appendChild(element("h1", null, "Needs a decision"));
  head.appendChild(
    element(
      "p",
      "muted",
      "Pull requests and findings waiting on you, ranked by merge blockage, severity and age.",
    ),
  );
  section.appendChild(head);

  if (!(session.features || []).includes("my-ci")) {
    section.appendChild(
      notice("Connect my-ci to list pull requests that need a decision."),
    );
    return section;
  }

  const error = element("p", "error");
  section.appendChild(error);

  const table = element("table", "repos");
  const headerRow = element("tr");
  for (const title of ["#", "Pull request", "Why it ranks", "Age", "Link"]) {
    headerRow.appendChild(element("th", null, title));
  }
  table.appendChild(headerRow);
  const body = element("tbody");
  table.appendChild(body);
  section.appendChild(table);

  try {
    const meta = await api("/api/my-ci");
    if (meta.state !== "ok") {
      error.textContent = meta.reason || "my-ci cannot serve the decisions queue right now.";
      return section;
    }
    const answer = await api("/api/my-ci/decisions");
    if (answer.status === "unsupported") {
      table.hidden = true;
      section.appendChild(notice("This my-ci doesn't report decisions yet."));
      return section;
    }
    const ranked = rankDecisionItems(answer.items || []);
    body.replaceChildren();
    if (!ranked.length) {
      const tr = element("tr");
      const cell = element("td", null, "Nothing needs a decision right now.");
      cell.colSpan = 5;
      tr.appendChild(cell);
      body.appendChild(tr);
      return section;
    }
    ranked.forEach((item, index) => {
      const tr = element("tr");
      tr.appendChild(element("td", "mono", String(index + 1)));
      const pr = element("td");
      pr.appendChild(element("div", null, `${item.repo} #${item.number}`));
      pr.appendChild(element("div", "muted", item.title));
      if (item.summary) {
        pr.appendChild(element("div", "mono muted", item.summary));
      }
      tr.appendChild(pr);
      tr.appendChild(element("td", null, rankExplanation(item)));
      tr.appendChild(element("td", null, formatAgeSeconds(item.ageSeconds)));
      const linkCell = element("td");
      const link = element("a", "toolbar-item", "Open pull request");
      link.setAttribute("href", item.url);
      link.setAttribute("rel", "noopener noreferrer");
      linkCell.appendChild(link);
      tr.appendChild(linkCell);
      body.appendChild(tr);
    });
  } catch (failure) {
    error.textContent = failure.message || "The decisions queue could not be loaded.";
  }

  return section;
}