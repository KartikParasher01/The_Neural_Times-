(function () {
  "use strict";

  const UPCOMING_DESKS = {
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
    const buildStoryFigure = (story, figClass) => {
      const url = story.image_url || "assets/fallbacks/default.svg";
      const isSafeLocal = url.startsWith("assets/");
      const safeSrc = isSafeLocal ? url : safeHttpUrl(url) || "assets/fallbacks/default.svg";
      const figure = el("figure", figClass);
      const img = document.createElement("img");
      img.src = safeSrc;
      img.alt = story.image_alt || story.title;
      img.loading = figClass.includes("lead") ? "eager" : "lazy";
      img.decoding = "async";
      img.addEventListener("error", () => {
        if (img.dataset.fallbackApplied) return;
        img.dataset.fallbackApplied = "1";
        img.src = "assets/fallbacks/default.svg";
      });
      figure.appendChild(img);
      const creditText = story.image_credit || story.source_name;
      if (creditText) {
        const cap = el(
          "figcaption",
          "story-figure-caption",
          story.image_extraction_status === "fallback"
            ? `Illustration: ${creditText}`
            : `Image: ${creditText}`
        );
        figure.appendChild(cap);
      }
      return figure;
    };

    leadEl.appendChild(buildStoryFigure(lead, "story-figure story-figure-lead"));
    leadEl.appendChild(buildMetaLine(lead.source_name, lead.published_ist));
    const leadH2 = el("h2");
    leadH2.appendChild(link(lead.title, lead.source_url));
    leadEl.appendChild(leadH2);
    leadEl.appendChild(el("p", "", lead.excerpt));
    leadEl.appendChild(link("Read original source \u2197", lead.source_url, "read-link"));

    rest.slice(0, 4).forEach((story) => {
      const card = el("article", "story-card");
      card.appendChild(buildStoryFigure(story, "story-figure story-figure-card"));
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
      [stats.papers_total, "Research Papers"],
      [stats.papers_foundational, "Foundational Papers"],
      [stats.repos_total || 0, "GitHub Repos Tracked"],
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

  function setupDevelopers(repos, stats) {
    const statsEl = document.getElementById("developers-stats");
    const introEl = document.getElementById("developers-intro");
    statsEl.textContent = "";

    const mode = stats.repos_ranking_mode || "cold_start";
    if (mode === "cold_start") {
      introEl.textContent =
        "Cold-start ranking (Day 1 snapshots only — no star-growth delta claimed yet). " +
        "Scores combine activity recency (40%), AI relevance (35%), and popularity (25%).";
    } else {
      introEl.textContent =
        "Growth ranking computed from real multi-day GitHub snapshots: " +
        "star growth (40%), AI relevance (25%), recency (20%), and popularity (15%).";
    }

    [
      [stats.repos_total || 0, "Tracked Repos"],
      [stats.repos_displayed || 0, "Ranked Shown"],
    ].forEach(([val, lbl]) => {
      const wrap = el("div");
      wrap.appendChild(el("strong", "", val));
      wrap.appendChild(el("span", "", lbl));
      statsEl.appendChild(wrap);
    });

    const searchInput = document.getElementById("developers-search");
    const filterButtons = Array.from(document.querySelectorAll("#developers-filters .pill"));
    const countEl = document.getElementById("developers-count");
    const listEl = document.getElementById("developers-list");

    let activeFilter = "all";

    function draw() {
      const query = searchInput.value.trim().toLowerCase();
      const filtered = repos.filter((repo) => {
        if (activeFilter !== "all" && repo.category !== activeFilter) return false;
        if (!query) return true;
        const haystack = [
          repo.full_name,
          repo.description || "",
          repo.language || "",
          repo.category || "",
          (repo.topics || []).join(" "),
        ]
          .join(" ")
          .toLowerCase();
        return haystack.includes(query);
      });

      countEl.textContent = `Showing ${filtered.length} of ${repos.length} ranked repositories`;
      listEl.textContent = "";

      if (!filtered.length) {
        listEl.appendChild(el("p", "empty-state", "No repositories match that filter."));
        return;
      }

      filtered.forEach((repo) => {
        const card = el("article", "repo-card");

        const top = el("div", "repo-top");
        top.appendChild(el("span", "repo-rank", `#${repo.rank}`));
        top.appendChild(el("span", "repo-score", `Score ${Number(repo.score).toFixed(1)}`));
        card.appendChild(top);

        const badges = el("div", "paper-badges");
        if (repo.category) badges.appendChild(el("span", "badge", repo.category));
        if (repo.language) badges.appendChild(el("span", "badge", repo.language));
        badges.appendChild(
          el("span", "badge", repo.license_spdx || "License N/A")
        );
        if (repo.star_growth !== null && repo.star_growth !== undefined) {
          badges.appendChild(
            el("span", "badge badge-growth", `+${repo.star_growth.toLocaleString()} stars`)
          );
        } else {
          badges.appendChild(el("span", "badge badge-cold", "cold-start"));
        }
        card.appendChild(badges);

        const h3 = el("h3");
        h3.appendChild(link(repo.full_name, repo.repo_url));
        card.appendChild(h3);
        card.appendChild(
          el("p", "repo-desc", repo.description || "No repository description provided.")
        );

        const metrics = el("div", "repo-metrics");
        const starsSpan = el("span");
        starsSpan.appendChild(el("strong", "", Number(repo.stars).toLocaleString()));
        starsSpan.appendChild(document.createTextNode(" stars"));
        metrics.appendChild(starsSpan);

        const forksSpan = el("span");
        forksSpan.appendChild(el("strong", "", Number(repo.forks).toLocaleString()));
        forksSpan.appendChild(document.createTextNode(" forks"));
        metrics.appendChild(forksSpan);

        metrics.appendChild(el("span", "", `Snapshot ${repo.snapshot_date}`));
        metrics.appendChild(link("GitHub \u2197", repo.repo_url));
        card.appendChild(metrics);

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
    const views = Array.from(document.querySelectorAll(".desk-view"));
    const upcomingView = document.getElementById("desk-upcoming");
    const upcomingPhase = document.getElementById("upcoming-phase");
    const upcomingTitle = document.getElementById("upcoming-title");
    const upcomingCopy = document.getElementById("upcoming-copy");

    function showCustomView(viewId, activeTabDesk) {
      tabs.forEach((t) => t.classList.toggle("is-active", t.dataset.desk === activeTabDesk));
      views.forEach((v) => (v.hidden = v.id !== viewId));
    }

    function showDesk(desk) {
      const builtViewId = {
        today: "desk-today",
        research: "desk-research",
        developers: "desk-developers",
        models: "desk-models",
        benchmarks: "desk-benchmarks",
      }[desk];

      if (builtViewId) {
        showCustomView(builtViewId, desk);
        return;
      }

      tabs.forEach((t) => t.classList.toggle("is-active", t.dataset.desk === desk));
      views.forEach((v) => (v.hidden = v !== upcomingView));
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
    return { showDesk, showCustomView };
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
    setupDevelopers(data.repos || [], data.stats || {});
    const nav = setupNavigation();
    if (typeof window.initNeuralTimesModels === "function") {
      window.initNeuralTimesModels(data.models || [], data.stats || {}, nav);
    }
  }

  init();
})();
