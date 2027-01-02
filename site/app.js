(function () {
  "use strict";

  function safeHttpUrl(raw) {
    if (typeof raw !== "string") return "";
    try {
      const parsed = new URL(raw);
      return parsed.protocol === "https:" || parsed.protocol === "http:" ? parsed.href : "";
    } catch {
      return "";
    }
  }

  function safeImageSrc(raw) {
    const fallback = "assets/fallbacks/default.svg?v=12";
    if (typeof raw !== "string" || !raw.trim()) return fallback;
    if (raw.startsWith("assets/")) return raw.includes("?") ? raw : `${raw}?v=12`;
    return safeHttpUrl(raw) || fallback;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function extLink(text, url, className) {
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

  function buildFigure(story, figClass) {
    const figure = el("figure", figClass);
    const img = document.createElement("img");
    img.src = safeImageSrc(story.image_url);
    img.alt = story.image_alt || story.title;
    img.loading = figClass.includes("lead") ? "eager" : "lazy";
    img.decoding = "async";
    img.addEventListener("error", () => {
      if (img.dataset.fallbackApplied) return;
      img.dataset.fallbackApplied = "1";
      img.src = "assets/fallbacks/default.svg?v=12";
    });
    figure.appendChild(img);

    const isExtracted = story.image_extraction_status === "extracted";
    const credit = story.image_credit || (isExtracted ? story.source_name : "The Neural Times");
    const caption = el(
      "figcaption",
      "story-figure-caption",
      isExtracted ? `Image: ${credit}` : `Illustration: ${credit}`
    );
    figure.appendChild(caption);
    return figure;
  }

  function setupModal() {
    const modal = document.getElementById("story-modal");
    const body = document.getElementById("modal-body");
    const closeBtn = document.getElementById("modal-close");
    const backdrop = document.getElementById("modal-backdrop");

    function close() {
      modal.hidden = true;
      document.body.style.overflow = "";
    }

    function open(story) {
      body.textContent = "";
      body.appendChild(buildMetaLine(story.source_name, story.published_ist));
      const modalTags = buildEditorialTags(story);
      if (modalTags) body.appendChild(modalTags);
      const title = el("h2", "modal-title", story.title);
      title.id = "modal-title";
      body.appendChild(title);
      body.appendChild(buildFigure(story, "story-figure story-figure-lead"));
      if (story.has_reviewed_summary) {
        const briefBox = el("div", "modal-brief-grid");
        const fields = [
          ["What happened", story.what_happened],
          ["Why it matters", story.why_it_matters],
          ["Practical applications", story.practical_applications],
          ["Source caveats", story.caveats],
        ];
        fields.forEach(([label, val]) => {
          if (!val) return;
          const row = el("div");
          row.appendChild(el("div", "modal-brief-label", label));
          row.appendChild(el("p", "modal-brief-text", val));
          briefBox.appendChild(row);
        });
        body.appendChild(briefBox);
      } else {
        body.appendChild(
          el(
            "p",
            "modal-summary",
            story.summary_full || story.excerpt || "Click below to read the full story at the publisher."
          )
        );
      }
      body.appendChild(
        extLink(`Read full article at ${story.source_name} \u2197`, story.source_url, "modal-source-btn")
      );
      const supporting = Array.isArray(story.supporting_sources) ? story.supporting_sources : [];
      if (supporting.length) {
        const supWrap = el("div", "modal-supporting");
        supWrap.appendChild(
          el("h3", "modal-supporting-heading", `Also covered by ${supporting.length} other source${supporting.length === 1 ? "" : "s"}`)
        );
        const supList = el("ul", "modal-supporting-list");
        supporting.forEach((srcItem) => {
          const li = el("li");
          li.appendChild(el("span", "modal-supporting-src", srcItem.source_name));
          li.appendChild(extLink(srcItem.title, srcItem.source_url));
          supList.appendChild(li);
        });
        supWrap.appendChild(supList);
        body.appendChild(supWrap);
      }
      const prov = el("p", "modal-provenance");
      prov.textContent =
        `Published: ${story.published_ist} · Source link verified from RSS · ` +
        `Image license: ${story.image_license || "Attribution required"}`;
      body.appendChild(prov);

      modal.hidden = false;
      document.body.style.overflow = "hidden";
      closeBtn.focus();
    }

    closeBtn.addEventListener("click", close);
    backdrop.addEventListener("click", close);
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !modal.hidden) close();
    });

    return { open };
  }

  function buildEditorialTags(story) {
    const wrap = el("div", "editorial-tags");
    let count = 0;

    if (story.recency_group === "earlier") {
      wrap.appendChild(el("span", "etag etag-recency", "Earlier"));
      count += 1;
    } else if (story.recency_group === "undated") {
      wrap.appendChild(el("span", "etag etag-recency", "Date unknown"));
      count += 1;
    }

    if (story.source_count && story.source_count >= 2) {
      wrap.appendChild(el("span", "etag etag-sources", `${story.source_count} sources`));
      count += 1;
    }

    if (story.content_kind && story.content_kind !== "fact") {
      const kindCls =
        story.content_kind === "discussion" ? "etag etag-kind-discussion" : "etag etag-kind";
      wrap.appendChild(el("span", kindCls, story.content_kind));
      count += 1;
    }

    if (story.editorial_format && story.editorial_format !== "News Brief") {
      wrap.appendChild(el("span", "etag etag-format", story.editorial_format));
      count += 1;
    }

    const regions = Array.isArray(story.region_tags) ? story.region_tags : [];
    const distinctRegions = regions.filter((r) => r && r !== "Global" && r !== "United States");
    const displayRegions = distinctRegions.length ? distinctRegions.slice(0, 2) : [];
    displayRegions.forEach((region) => {
      wrap.appendChild(el("span", "etag etag-region", region));
      count += 1;
    });

    return count ? wrap : null;
  }

  function buildLeadHighlights(lead) {
    const hasQuote = Boolean(lead.pull_quote && lead.pull_quote.trim());
    const hasStat = Boolean(lead.key_stat && lead.key_stat.trim());
    const hasTakeaway = Boolean(lead.takeaway && lead.takeaway.trim());
    if (!hasQuote && !hasStat && !hasTakeaway) return null;

    const box = el("div", "lead-highlights");
    if (hasQuote) {
      const item = el("div");
      item.appendChild(el("div", "lead-highlight-label", "Verified Quote"));
      item.appendChild(el("blockquote", "lead-highlight-quote", `\u201C${lead.pull_quote}\u201D`));
      if (lead.pull_quote_source) {
        item.appendChild(el("div", "lead-highlight-source", `\u2014 ${lead.pull_quote_source}`));
      }
      box.appendChild(item);
    }
    if (hasStat) {
      const item = el("div");
      item.appendChild(el("div", "lead-highlight-label", "Key Statistic"));
      item.appendChild(el("div", "lead-highlight-stat", lead.key_stat));
      if (lead.key_stat_source) {
        item.appendChild(el("div", "lead-highlight-source", `Source: ${lead.key_stat_source}`));
      }
      box.appendChild(item);
    }
    if (hasTakeaway) {
      const item = el("div");
      item.appendChild(el("div", "lead-highlight-label", "Editorial Takeaway"));
      item.appendChild(el("div", "", lead.takeaway));
      box.appendChild(item);
    }
    return box;
  }

  function buildStoryCard(story, openModal) {
    const catClass = story.section ? `story-card cat-${story.section}` : "story-card";
    const card = el("article", catClass);
    const figBtn = el("button", "headline-btn");
    figBtn.type = "button";
    figBtn.appendChild(buildFigure(story, "story-figure story-figure-card"));
    figBtn.addEventListener("click", () => openModal(story));
    card.appendChild(figBtn);

    card.appendChild(buildMetaLine(story.source_name, story.published_ist));
    const tags = buildEditorialTags(story);
    if (tags) card.appendChild(tags);
    const h3 = el("h3");
    const titleBtn = el("button", "headline-btn", story.title);
    titleBtn.type = "button";
    titleBtn.addEventListener("click", () => openModal(story));
    h3.appendChild(titleBtn);
    card.appendChild(h3);

    if (story.has_summary && story.excerpt && story.excerpt !== "No source excerpt provided.") {
      card.appendChild(el("p", "", story.excerpt));
    }

    const actions = el("div", "card-actions");
    const summaryBtn = el("button", "read-link", "Read brief");
    summaryBtn.type = "button";
    summaryBtn.addEventListener("click", () => openModal(story));
    actions.appendChild(summaryBtn);
    actions.appendChild(extLink("Source \u2197", story.source_url, "read-link"));
    card.appendChild(actions);
    return card;
  }

  function renderTicker(stories, openModal) {
    const track = document.getElementById("ticker-track");
    track.textContent = "";
    const tickerStories = stories.slice(0, 8);
    if (!tickerStories.length) return;

    // Seamless infinite marquee; pauses cleanly on hover.
    const loop = tickerStories.concat(tickerStories);
    loop.forEach((story) => {
      const item = el("span", "ticker-item");
      item.appendChild(el("span", "ticker-source", story.source_name));
      const btn = el("button", "headline-btn", story.title);
      btn.type = "button";
      btn.addEventListener("click", () => openModal(story));
      item.appendChild(btn);
      track.appendChild(item);
    });
  }

  function renderFrontPage(stories, researchBriefs, stats, edition, openModal) {
    const leadEl = document.getElementById("lead-story");
    const gridEl = document.getElementById("secondary-grid");
    const wireEl = document.getElementById("wire-list");
    const metaEl = document.getElementById("today-stats");

    leadEl.textContent = "";
    gridEl.textContent = "";
    wireEl.textContent = "";
    metaEl.textContent = "";

    if (!stories.length) {
      leadEl.appendChild(
        el("p", "empty-state", "No news stories exported yet. Run python -m src.main and python -m src.export_site.")
      );
      return;
    }

    const [lead, ...rest] = stories;
    const leadFigBtn = el("button", "headline-btn");
    leadFigBtn.type = "button";
    leadFigBtn.style.display = "block";
    leadFigBtn.style.width = "100%";
    leadFigBtn.appendChild(buildFigure(lead, "story-figure story-figure-lead"));
    leadFigBtn.addEventListener("click", () => openModal(lead));
    leadEl.appendChild(leadFigBtn);

    leadEl.appendChild(buildMetaLine(lead.source_name, lead.published_ist));
    const leadTags = buildEditorialTags(lead);
    if (leadTags) leadEl.appendChild(leadTags);
    const h2 = el("h2");
    const leadTitleBtn = el("button", "headline-btn", lead.title);
    leadTitleBtn.type = "button";
    leadTitleBtn.addEventListener("click", () => openModal(lead));
    h2.appendChild(leadTitleBtn);
    leadEl.appendChild(h2);
    if (lead.has_summary && lead.excerpt && lead.excerpt !== "No source excerpt provided.") {
      leadEl.appendChild(el("p", "", lead.excerpt));
    }
    const leadHighlights = buildLeadHighlights(lead);
    if (leadHighlights) leadEl.appendChild(leadHighlights);

    const leadActions = el("div", "card-actions");
    const briefBtn = el("button", "read-link", "Read story brief");
    briefBtn.type = "button";
    briefBtn.addEventListener("click", () => openModal(lead));
    leadActions.appendChild(briefBtn);
    leadActions.appendChild(extLink("Read original source \u2197", lead.source_url, "read-link"));
    leadEl.appendChild(leadActions);

    // Top 4 secondary stories (preferring extracted images when available)
    const secondaryPool = rest.slice(0, 4);
    secondaryPool.forEach((story) => gridEl.appendChild(buildStoryCard(story, openModal)));

    // Compact Latest Updates sidebar (next 10 distinct stories — no dupes with Lead or Top 4)
    const wirePool = rest.slice(4, 14);
    wirePool.forEach((story) => {
      const li = el("li", "wire-item");
      li.appendChild(buildMetaLine(story.source_name, story.published_ist));
      const btn = el("button", "headline-btn", story.title);
      btn.type = "button";
      btn.addEventListener("click", () => openModal(story));
      li.appendChild(btn);
      wireEl.appendChild(li);
    });

    // Topic news sections pull strictly from stories NOT already shown above!
    const usedIds = new Set([
      lead.article_id,
      ...secondaryPool.map((s) => s.article_id),
      ...wirePool.map((s) => s.article_id),
    ]);
    const remaining = stories.filter((s) => !usedIds.has(s.article_id));

    const sections = [
      ["models", "section-models", "grid-models"],
      ["research", "section-research", "grid-research"],
      ["industry", "section-industry", "grid-industry"],
      ["developers", "section-developers", "grid-developers"],
      ["policy", "section-policy", "grid-policy"],
      ["infrastructure", "section-infrastructure", "grid-infrastructure"],
      ["conversation", "section-conversation", "grid-conversation"],
      ["explainers", "section-explainers", "grid-explainers"],
    ];

    sections.forEach(([key, sectionId, gridId]) => {
      const secEl = document.getElementById(sectionId);
      const secGrid = document.getElementById(gridId);
      secGrid.textContent = "";
      const bucket = remaining.filter((s) => s.section === key).slice(0, 3);
      if (bucket.length) {
        secEl.hidden = false;
        bucket.forEach((story) => secGrid.appendChild(buildStoryCard(story, openModal)));
      } else if (key === "research" && researchBriefs.length) {
        secEl.hidden = false;
      } else {
        secEl.hidden = true;
      }
    });

    // Compact arXiv preprint briefs under Research Developments
    const briefsWrap = document.getElementById("research-briefs-wrap");
    const briefsList = document.getElementById("research-briefs-list");
    briefsList.textContent = "";
    if (researchBriefs.length) {
      briefsWrap.hidden = false;
      researchBriefs.forEach((paper) => {
        const li = el("li", "brief-item");
        li.appendChild(buildMetaLine(paper.source_name, paper.published_ist));
        li.appendChild(extLink(paper.title, paper.source_url));
        briefsList.appendChild(li);
      });
    } else {
      briefsWrap.hidden = true;
    }

    // Subtle edition metadata footer strip
    const reviewedCount = Number(stats.reviewed_summaries || 0);
    const items = [
      ["Edition updated:", edition.generated_at_ist],
      ["Today / Earlier (IST):", `${stats.today_count || 0} / ${stats.earlier_count || 0}`],
      ["Active news sources:", String(stats.news_sources_active || 0)],
      ["Multi-source stories:", String(stats.multi_source_events || 0)],
      ["Archived articles:", (stats.news_documents_total || 0).toLocaleString()],
      [
        "Pipeline mode:",
        reviewedCount > 0
          ? `Clustered & ranked RSS · ${reviewedCount} reviewed brief${reviewedCount === 1 ? "" : "s"}`
          : "Clustered & ranked RSS (source excerpts)",
      ],
    ];
    items.forEach(([lbl, val]) => {
      const span = el("span");
      span.appendChild(el("strong", "", `${lbl} `));
      span.appendChild(document.createTextNode(val));
      metaEl.appendChild(span);
    });
  }

  function setupHeaderControls(stories, researchBriefs, modal) {
    const searchBtn = document.getElementById("header-search-btn");
    const searchPanel = document.getElementById("search-panel");
    const searchInput = document.getElementById("news-search-input");
    const clearBtn = document.getElementById("search-clear-btn");
    const resultsWrap = document.getElementById("search-results-wrap");
    const resultsCount = document.getElementById("search-results-count");
    const resultsList = document.getElementById("search-results-list");
    const briefBtn = document.getElementById("daily-brief-btn");

    const allSearchable = stories.concat(researchBriefs || []);

    function drawSearch() {
      const q = searchInput.value.trim().toLowerCase();
      if (!q) {
        resultsWrap.hidden = true;
        resultsList.textContent = "";
        return;
      }
      const matches = allSearchable.filter((item) => {
        const hay = `${item.title} ${item.source_name} ${item.excerpt || ""}`.toLowerCase();
        return hay.includes(q);
      });
      resultsWrap.hidden = false;
      resultsCount.textContent = `${matches.length} matching article${matches.length === 1 ? "" : "s"}`;
      resultsList.textContent = "";
      matches.slice(0, 12).forEach((story) => {
        const li = el("li");
        li.appendChild(buildMetaLine(story.source_name, story.published_ist));
        const btn = el("button", "headline-btn", story.title);
        btn.type = "button";
        btn.addEventListener("click", () => modal.open(story));
        li.appendChild(btn);
        resultsList.appendChild(li);
      });
    }

    searchBtn.addEventListener("click", () => {
      const willOpen = searchPanel.hidden;
      searchPanel.hidden = !willOpen;
      searchBtn.setAttribute("aria-expanded", String(willOpen));
      if (willOpen) searchInput.focus();
    });

    searchInput.addEventListener("input", drawSearch);
    clearBtn.addEventListener("click", () => {
      searchInput.value = "";
      drawSearch();
      searchInput.focus();
    });

    briefBtn.addEventListener("click", () => {
      const body = document.getElementById("modal-body");
      const dialog = document.getElementById("story-modal");
      body.textContent = "";
      body.appendChild(buildMetaLine("The Daily Brief", "Morning Digest Preview"));
      const title = el("h2", "modal-title", "Today's Top 5 AI Headlines");
      title.id = "modal-title";
      body.appendChild(title);
      body.appendChild(
        el(
          "p",
          "modal-summary",
          "Preview of the automated morning email digest generated from your verified edition. Email delivery is planned for Milestone 5."
        )
      );
      const list = el("ul", "wire-list");
      stories.slice(0, 5).forEach((s) => {
        const li = el("li", "wire-item");
        li.appendChild(buildMetaLine(s.source_name, s.published_ist));
        li.appendChild(extLink(s.title, s.source_url));
        list.appendChild(li);
      });
      body.appendChild(list);
      dialog.hidden = false;
      document.body.style.overflow = "hidden";
      document.getElementById("modal-close").focus();
    });
  }

  function renderArchive(archiveEditions, currentEditionDate) {
    const section = document.getElementById("section-archive");
    const list = document.getElementById("archive-list");
    list.textContent = "";
    const past = (archiveEditions || []).filter(
      (ed) => ed.edition_date && ed.edition_date !== currentEditionDate
    );
    if (!past.length) {
      section.hidden = true;
      return;
    }
    section.hidden = false;
    past.slice(0, 6).forEach((ed) => {
      const card = el("article", "archive-card");
      card.appendChild(el("h3", "", ed.edition_label || ed.edition_date));
      const meta = el("div", "story-meta");
      meta.appendChild(el("span", "", `${ed.story_count} stories · ${ed.multi_source_count || 0} multi-source`));
      card.appendChild(meta);
      const ul = el("ul");
      (ed.top_stories || []).forEach((s) => {
        const li = el("li");
        li.appendChild(extLink(s.title, s.source_url));
        ul.appendChild(li);
      });
      card.appendChild(ul);
      list.appendChild(card);
    });
  }

  function hidePageLoader(startTime) {
    const loader = document.getElementById("page-loader");
    if (!loader || loader.classList.contains("is-done")) return;
    const elapsed = Date.now() - startTime;
    const waitMs = Math.max(0, 900 - elapsed);
    window.setTimeout(() => {
      loader.classList.add("is-done");
      window.setTimeout(() => {
        loader.hidden = true;
      }, 480);
    }, waitMs);
  }

  function init() {
    const startTime = Date.now();
    // Safety cap so the loader never traps the user on slow connections.
    window.setTimeout(() => hidePageLoader(0), 2000);

    const data = window.NEURAL_TIMES_DATA;
    if (!data) {
      document.getElementById("edition-date").textContent =
        "Missing site/data.js — run python -m src.export_site";
      hidePageLoader(startTime);
      return;
    }

    const activeSources = (data.stats && data.stats.news_sources_active) || 0;
    document.getElementById("edition-date").textContent = data.edition.date_label;
    document.getElementById("edition-freshness").textContent =
      `Updated ${data.edition.generated_at_ist}`;
    const statusText = document.getElementById("edition-status-text");
    statusText.textContent = "";
    statusText.appendChild(el("strong", "", "LIVE EDITION"));
    statusText.appendChild(
      document.createTextNode(` · ${activeSources} verified RSS sources · No LLM filler`)
    );

    const modal = setupModal();
    setupHeaderControls(data.stories || [], data.research_briefs || [], modal);
    // Rotate ticker across distinct stories starting after Lead? Actually show distinct Top 5 headlines cleanly
    renderTicker(data.stories || [], modal.open);
    renderFrontPage(
      data.stories || [],
      data.research_briefs || [],
      data.stats || {},
      data.edition || {},
      modal.open
    );
    renderArchive(data.archive_editions || [], (data.edition || {}).edition_date_ist);
    if (document.readyState === "complete") {
      hidePageLoader(startTime);
    } else {
      window.addEventListener("load", () => hidePageLoader(startTime), { once: true });
    }
  }

  init();
})();
