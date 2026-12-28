(function () {
  "use strict";

  const UPCOMING_DESKS = {
    developers: {
      phase: "Phase 3 — Next Up",
      title: "Developers Desk (GitHub Discovery)",
      copy: "Will display a reproducible daily ranking of up to 20 AI repositories using real GitHub REST API snapshots, star growth history, and README summaries.",
    },
    models: {
      phase: "Phase 4",
      title: "Global AI Model Directory",
      copy: "Will track exact model versions, independent filters (country, license, capability), separate context/input/output token limits, and historical provider pricing.",
    },
    industry: {
      phase: "Phase 5",
      title: "Industry Intelligence",
      copy: "Will organize verified company adoption cases by sector, distinguishing vendor-reported claims from independently measured impact.",
    },
    conversation: {
      phase: "Phase 6 (Permission-Dependent)",
      title: "The Conversation",
      copy: "Planned top-10 community discussion digest subject to approved Reddit API access — or a clearly labelled permitted fallback such as Hacker News.",
    },
    benchmarks: {
      phase: "Phase 7",
      title: "Benchmark Intelligence",
      copy: "Will compare exact model versions only within comparable evaluation cohorts, with source links, test settings, units, and honest N/A states.",
    },
  };

  function safeHttpUrl(raw) {
    if (typeof raw !== "string") return "";
    try {
      const parsed = new URL(raw);
      return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : "";
    } catch {
      return "";
    }
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function link(text, url, className) {
    const safeUrl = safeHttpUrl(url);
    if (!safeUrl) return el("span", className, text);
    const a = el("a", className, text);
    a.href = safeUrl;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  function buildMetaLine(sourceName, dateText) {
    const meta = el("div", "story-meta");
    meta.appendChild(el("span", "source-pill", sourceName));
    meta.appendChild(el("span", "", dateText));
    return meta;
  }

  function renderTicker(stories) {
    const track = document.getElementById("ticker-track");
    track.textContent = "";
    stories.slice(0, 6).forEach((story) => {
      const item = el("span", "ticker-item");
      item.appendChild(el("span", "ticker-source", story.source_name));
      item.appendChild(link(story.title, story.source_url));
      track.appendChild(item);
    });
  }

  function renderToday(stories, stats) {
    const leadEl = document.getElementById("lead-story");
    const gridEl = document.getElementById("secondary-grid");
    const wireEl = document.getElementById("wire-list");
    const statsEl = document.getElementById("today-stats");

    leadEl.textContent = "";
    gridEl.textContent = "";
    wireEl.textContent = "";
    statsEl.textContent = "";

    if (!stories.length) {
      leadEl.appendChild(
        el("p", "empty-state", "No stories exported yet. Run python -m src.main and python -m src.export_site.")
      );
      return;
    }

    const [lead, ...rest] = stories;
    leadEl.appendChild(buildMetaLine(lead.source_name, lead.published_ist));
    const leadH2 = el("h2");
    leadH2.appendChild(link(lead.title, lead.source_url));
    leadEl.appendChild(leadH2);
    leadEl.appendChild(el("p", "", lead.excerpt));
    leadEl.appendChild(link("Read original source \u2197", lead.source_url, "read-link"));

    rest.slice(0, 4).forEach((story) => {
      const card = el("article", "story-card");
      card.appendChild(buildMetaLine(story.source_name, story.published_ist));
      const h3 = el("h3");
      h3.appendChild(link(story.title, story.source_url));
      card.appendChild(h3);
      card.appendChild(el("p", "", story.excerpt));
      card.appendChild(link("Source \u2197", story.source_url, "read-link"));
      gridEl.appendChild(card);
    });

    const wireStories = rest.slice(4);
    wireStories.forEach((story) => {
      const li = el("li", "wire-item");
      li.appendChild(buildMetaLine(story.source_name, story.published_ist));
      li.appendChild(link(story.title, story.source_url));
      wireEl.appendChild(li);
    });

    const statItems = [
      [stats.news_documents_total.toLocaleString(), "RSS Articles Stored"],
      [stats.news_sources_active, "Active News Feeds"],
      [stats.papers_total, "Research Papers"],
      [stats.papers_foundational, "Foundational Papers"],
    ];
    statItems.forEach(([value, label]) => {
      const box = el("div", "stat-box");
      box.appendChild(el("span", "stat-value", value));
      box.appendChild(el("span", "stat-label", label));
      statsEl.appendChild(box);
    });
  }

  function formatAuthors(authors) {
    if (!Array.isArray(authors) || !authors.length) return "Authors unavailable";
    if (authors.length <= 4) return authors.join(", ");
    return `${authors.slice(0, 4).join(", ")} + ${authors.length - 4} more`;
  }

  function setupResearch(papers, stats) {
    const statsEl = document.getElementById("research-stats");
    statsEl.textContent = "";
    [
      [stats.papers_total, "Total Papers"],
      [stats.papers_foundational, "Foundational"],
    ].forEach(([val, lbl]) => {
      const wrap = el("div");
      wrap.appendChild(el("strong", "", val));
      wrap.appendChild(el("span", "", lbl));
      statsEl.appendChild(wrap);
    });

    const searchInput = document.getElementById("research-search");
    const filterButtons = Array.from(document.querySelectorAll("#research-filters .pill"));
    const countEl = document.getElementById("research-count");
    const listEl = document.getElementById("research-list");

    let activeFilter = "all";

    function draw() {
      const query = searchInput.value.trim().toLowerCase();
      const filtered = papers.filter((paper) => {
        if (activeFilter === "foundational" && !paper.is_foundational) return false;
        if (
          activeFilter !== "all" &&
          activeFilter !== "foundational" &&
          !paper.categories.includes(activeFilter)
        ) {
          return false;
        }
        if (!query) return true;
        const haystack = [
          paper.title,
          paper.abstract || "",
          paper.arxiv_id,
          (paper.authors || []).join(" "),
          (paper.categories || []).join(" "),
        ]
          .join(" ")
          .toLowerCase();
        return haystack.includes(query);
      });

      countEl.textContent = `Showing ${filtered.length} of ${papers.length} papers`;
      listEl.textContent = "";

      if (!filtered.length) {
        listEl.appendChild(el("p", "empty-state", "No papers match that search or category."));
        return;
      }

      filtered.forEach((paper) => {
        const card = el("article", "paper-card");

        const badges = el("div", "paper-badges");
        if (paper.is_foundational) {
          badges.appendChild(el("span", "badge badge-foundational", "Foundational"));
        }
        badges.appendChild(el("span", "badge", paper.publication_status || "preprint"));
        if (paper.primary_category) {
          badges.appendChild(el("span", "badge", paper.primary_category));
        }
        if (paper.published_year) {
          badges.appendChild(el("span", "badge", paper.published_year));
        }
        badges.appendChild(el("span", "badge", `${paper.arxiv_id}${paper.version || ""}`));
        card.appendChild(badges);

        const h3 = el("h3");
        h3.appendChild(link(paper.title, paper.abs_url));
        card.appendChild(h3);
        card.appendChild(el("p", "paper-authors", formatAuthors(paper.authors)));

        if (paper.abstract) {
          const details = el("details", "paper-abstract");
          details.appendChild(el("summary", "", "Read abstract"));
          details.appendChild(el("p", "", paper.abstract));
          card.appendChild(details);
        }

        const links = el("div", "paper-links");
        links.appendChild(link("arXiv page \u2197", paper.abs_url));
        if (paper.pdf_url) {
          links.appendChild(link("PDF \u2197", paper.pdf_url));
        }
        card.appendChild(links);

        listEl.appendChild(card);
      });
    }

    searchInput.addEventListener("input", draw);
    filterButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        activeFilter = btn.dataset.filter;
        filterButtons.forEach((b) => b.classList.toggle("is-active", b === btn));
        draw();
      });
    });

    draw();
  }

  function setupNavigation() {
    const tabs = Array.from(document.querySelectorAll(".nav-tab"));
    const todayView = document.getElementById("desk-today");
    const researchView = document.getElementById("desk-research");
    const upcomingView = document.getElementById("desk-upcoming");
    const upcomingPhase = document.getElementById("upcoming-phase");
    const upcomingTitle = document.getElementById("upcoming-title");
    const upcomingCopy = document.getElementById("upcoming-copy");

    function showDesk(desk) {
      tabs.forEach((t) => t.classList.toggle("is-active", t.dataset.desk === desk));
      todayView.hidden = desk !== "today";
      researchView.hidden = desk !== "research";
      upcomingView.hidden = desk === "today" || desk === "research";

      if (UPCOMING_DESKS[desk]) {
        upcomingPhase.textContent = UPCOMING_DESKS[desk].phase;
        upcomingTitle.textContent = UPCOMING_DESKS[desk].title;
        upcomingCopy.textContent = UPCOMING_DESKS[desk].copy;
      }
    }

    tabs.forEach((tab) => {
      tab.addEventListener("click", () => showDesk(tab.dataset.desk));
    });
    document.getElementById("back-to-today").addEventListener("click", () => showDesk("today"));
  }

  function init() {
    const data = window.NEURAL_TIMES_DATA;
    if (!data) {
      document.getElementById("edition-date").textContent =
        "Missing site/data.js — run python -m src.export_site";
      return;
    }

    document.getElementById("edition-date").textContent = data.edition.date_label;
    document.getElementById("edition-freshness").textContent =
      `Updated ${data.edition.generated_at_ist}`;

    renderTicker(data.stories || []);
    renderToday(data.stories || [], data.stats || {});
    setupResearch(data.papers || [], data.stats || {});
    setupNavigation();
  }

  init();
})();
