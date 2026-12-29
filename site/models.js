(function () {
  "use strict";

  const MODEL_CATEGORIES = [
    "All",
    "General-purpose LLMs",
    "Reasoning",
    "Coding",
    "Multimodal",
    "Image generation",
    "Video generation",
    "Audio and speech",
    "Embeddings",
    "Rerankers",
  ];

  const MAX_COMPARE = 4;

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

  function extLink(text, url, className) {
    const safe = safeHttpUrl(url);
    if (!safe) return el("span", className, `${text} (N/A)`);
    const a = el("a", className, text);
    a.href = safe;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  }

  function formatNumber(val, suffix) {
    if (val === null || val === undefined) return "N/A";
    return `${Number(val).toLocaleString()}${suffix || ""}`;
  }

  function formatContext(tokens) {
    if (tokens === null || tokens === undefined) return "N/A";
    if (tokens >= 1000000) return `${(tokens / 1000000).toFixed(tokens % 1000000 === 0 ? 0 : 1)}M tokens`;
    if (tokens >= 1000) return `${Math.round(tokens / 1000)}K tokens`;
    return `${tokens} tokens`;
  }

  function formatPrice(val, currency) {
    if (val === null || val === undefined) return "N/A";
    if (val === 0) return "Free ($0)";
    return `$${val}`;
  }

  function formatAccessLabel(accessType) {
    const labels = {
      proprietary_api: "Proprietary API",
      open_weights: "Open weights",
      both: "API + Open weights",
      research_access: "Research access",
    };
    return labels[accessType] || accessType || "Unknown";
  }

  function formatTierLabel(tier) {
    const labels = {
      free: "Free / Local",
      freemium: "Free tier + Paid",
      paid: "Paid API",
      none: "Self-hosted",
    };
    return labels[tier] || tier || "Unknown";
  }

  function buildLogo(model, sizeClass) {
    const logo = el("span", `model-logo ${sizeClass || ""}`, model.logo_code || "AI");
    logo.style.backgroundColor = model.logo_color || "#231f1b";
    logo.setAttribute("aria-hidden", "true");
    return logo;
  }

  function initModelsDesk(models, stats, nav) {
    const state = {
      category: "All",
      developer: "",
      country: "",
      licenseType: "",
      pricingTier: "",
      contextBucket: "",
      priceBucket: "",
      releaseYear: "",
      query: "",
      sort: "release_desc",
      view: "grid",
      page: 1,
      pageSize: 8,
      compareIds: [],
      activeModelId: null,
    };

    const byId = new Map(models.map((m) => [m.model_id, m]));
    const bySlug = new Map(models.map((m) => [m.slug, m]));

    // Populate filter dropdowns dynamically from dataset
    const populateSelect = (id, values, labelFn) => {
      const sel = document.getElementById(id);
      if (!sel) return;
      values.forEach((v) => {
        const opt = document.createElement("option");
        opt.value = String(v);
        opt.textContent = labelFn ? labelFn(v) : String(v);
        sel.appendChild(opt);
      });
    };

    populateSelect("filter-developer", Array.from(new Set(models.map((m) => m.developer))).sort());
    populateSelect("filter-country", Array.from(new Set(models.map((m) => m.country))).sort());
    populateSelect("filter-license", ["permissive", "restrictive", "proprietary", "unknown"], (v) => ({
      permissive: "Permissive (MIT / Apache)",
      restrictive: "Custom / Restrictive",
      proprietary: "Proprietary",
      unknown: "Unverified / Unknown",
    }[v]));
    populateSelect("filter-tier", ["free", "freemium", "paid", "none"], formatTierLabel);
    populateSelect(
      "filter-year",
      Array.from(new Set(models.map((m) => (m.release_date ? m.release_date.slice(0, 4) : null)).filter(Boolean))).sort().reverse()
    );

    // Header stats
    const statsEl = document.getElementById("models-stats");
    statsEl.textContent = "";
    [
      [stats.models_total || models.length, "Models Listed"],
      [stats.models_countries || 0, "Countries"],
      [stats.models_sample_count || 0, "Sample Entries"],
    ].forEach(([val, lbl]) => {
      const box = el("div");
      box.appendChild(el("strong", "", val));
      box.appendChild(el("span", "", lbl));
      statsEl.appendChild(box);
    });

    // Category tabs
    const catBar = document.getElementById("models-categories");
    catBar.textContent = "";
    MODEL_CATEGORIES.forEach((cat) => {
      const btn = el("button", `pill${cat === "All" ? " is-active" : ""}`, cat);
      btn.type = "button";
      btn.dataset.category = cat;
      btn.addEventListener("click", () => {
        state.category = cat;
        state.page = 1;
        catBar.querySelectorAll(".pill").forEach((b) => b.classList.toggle("is-active", b === btn));
        renderDirectory();
      });
      catBar.appendChild(btn);
    });

    function toggleCompare(modelId) {
      const idx = state.compareIds.indexOf(modelId);
      if (idx >= 0) {
        state.compareIds.splice(idx, 1);
      } else {
        if (state.compareIds.length >= MAX_COMPARE) {
          window.alert(`You can compare up to ${MAX_COMPARE} models at once. Remove one first.`);
          return;
        }
        state.compareIds.push(modelId);
      }
      renderCompareTray();
      renderDirectory();
      if (state.activeModelId === modelId) {
        const active = byId.get(modelId);
        if (active) renderProfile(active);
      }
    }

    function openProfile(model) {
      state.activeModelId = model.model_id;
      window.location.hash = `model/${encodeURIComponent(model.slug)}`;
      nav.showCustomView("desk-model-profile", "models");
      renderProfile(model);
      window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function openCompare() {
      if (state.compareIds.length < 2) {
        window.alert("Select at least 2 models to compare side by side.");
        return;
      }
      window.location.hash = `compare=${state.compareIds.map(encodeURIComponent).join(",")}`;
      nav.showCustomView("desk-model-compare", "models");
      renderComparison();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function openBenchmarks(preselectIds) {
      if (Array.isArray(preselectIds) && preselectIds.length) {
        state.compareIds = preselectIds.slice(0, MAX_COMPARE);
        renderCompareTray();
      }
      window.location.hash = state.compareIds.length
        ? `benchmarks?models=${state.compareIds.map(encodeURIComponent).join(",")}`
        : "benchmarks";
      nav.showCustomView("desk-benchmarks", "benchmarks");
      renderBenchmarks();
      window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function getFilteredModels() {
      const q = state.query.trim().toLowerCase();
      const filtered = models.filter((m) => {
        if (state.category !== "All" && !(m.categories || []).includes(state.category)) return false;
        if (state.developer && m.developer !== state.developer) return false;
        if (state.country && m.country !== state.country) return false;
        if (state.licenseType && m.license_type !== state.licenseType) return false;
        if (state.pricingTier && m.api_pricing_tier !== state.pricingTier) return false;
        if (state.releaseYear && (!m.release_date || !m.release_date.startsWith(state.releaseYear))) return false;

        if (state.contextBucket) {
          const ctx = m.context_window;
          if (state.contextBucket === "known" && (ctx === null || ctx === undefined)) return false;
          if (state.contextBucket === "32k" && (ctx === null || ctx < 32000)) return false;
          if (state.contextBucket === "128k" && (ctx === null || ctx < 128000)) return false;
        }
        if (state.priceBucket) {
          const p = m.input_price_per_1m;
          if (state.priceBucket === "free" && p !== 0 && m.api_pricing_tier !== "free") return false;
          if (state.priceBucket === "low" && (p === null || p > 1.0)) return false;
          if (state.priceBucket === "unknown" && p !== null) return false;
        }

        if (q) {
          const haystack = [
            m.name,
            m.family,
            m.developer,
            m.country,
            m.short_description,
            (m.categories || []).join(" "),
            (m.primary_capabilities || []).join(" "),
            (m.use_cases || []).join(" "),
          ]
            .join(" ")
            .toLowerCase();
          if (!haystack.includes(q)) return false;
        }
        return true;
      });

      filtered.sort((a, b) => {
        if (state.sort === "name_asc") return a.name.localeCompare(b.name);
        if (state.sort === "developer_asc") return a.developer.localeCompare(b.developer) || a.name.localeCompare(b.name);
        if (state.sort === "context_desc") return (b.context_window || -1) - (a.context_window || -1);
        if (state.sort === "price_asc") {
          const pa = a.input_price_per_1m === null ? 999999 : a.input_price_per_1m;
          const pb = b.input_price_per_1m === null ? 999999 : b.input_price_per_1m;
          return pa - pb || a.name.localeCompare(b.name);
        }
        return (b.release_date || "").localeCompare(a.release_date || "") || a.name.localeCompare(b.name);
      });

      return filtered;
    }

    function renderDirectory() {
      const allFiltered = getFilteredModels();
      const totalPages = state.pageSize === 0 ? 1 : Math.max(1, Math.ceil(allFiltered.length / state.pageSize));
      if (state.page > totalPages) state.page = totalPages;

      const start = state.pageSize === 0 ? 0 : (state.page - 1) * state.pageSize;
      const pageItems = state.pageSize === 0 ? allFiltered : allFiltered.slice(start, start + state.pageSize);

      document.getElementById("models-count").textContent =
        `Showing ${pageItems.length} of ${allFiltered.length} matching models (${models.length} total)`;

      const container = document.getElementById("models-results");
      container.textContent = "";

      if (!pageItems.length) {
        container.appendChild(el("p", "empty-state", "No models match the active filters. Try clearing a filter."));
        renderPagination(0, 1);
        return;
      }

      if (state.view === "table") {
        container.appendChild(buildTableView(pageItems));
      } else {
        const grid = el("div", "models-grid");
        pageItems.forEach((m) => grid.appendChild(buildModelCard(m)));
        container.appendChild(grid);
      }

      renderPagination(allFiltered.length, totalPages);
    }

    function buildModelCard(m) {
      const isSelected = state.compareIds.includes(m.model_id);
      const card = el("article", `model-card${isSelected ? " is-selected" : ""}`);

      const header = el("div", "model-card-head");
      header.appendChild(buildLogo(m));
      const titleWrap = el("div", "model-title-wrap");
      const h3 = el("h3");
      const titleBtn = el("button", "model-link-btn", m.name);
      titleBtn.type = "button";
      titleBtn.addEventListener("click", () => openProfile(m));
      h3.appendChild(titleBtn);
      titleWrap.appendChild(h3);
      titleWrap.appendChild(el("p", "model-dev-line", `${m.developer} · ${m.country} · ${m.version}`));
      header.appendChild(titleWrap);
      card.appendChild(header);

      const badges = el("div", "paper-badges");
      const statusClass =
        m.data_status === "verified"
          ? "badge-verified"
          : m.data_status === "partial"
            ? "badge-partial"
            : "badge-sample";
      const statusLabel =
        m.data_status === "partial"
          ? "HF Verified (partial)"
          : m.data_status === "sample"
            ? "Sample"
            : m.data_status;
      badges.appendChild(el("span", `badge ${statusClass}`, statusLabel));
      badges.appendChild(el("span", "badge", formatAccessLabel(m.access_type)));
      badges.appendChild(el("span", "badge", m.license_name));
      card.appendChild(badges);

      card.appendChild(el("p", "model-desc", m.short_description));

      const caps = el("div", "model-caps");
      (m.primary_capabilities || []).slice(0, 4).forEach((cap) => {
        caps.appendChild(el("span", "cap-chip", cap));
      });
      card.appendChild(caps);

      const specRow = el("div", "model-spec-row");
      const ctxCell = el("div");
      ctxCell.appendChild(el("span", "spec-label", "Context"));
      ctxCell.appendChild(el("strong", "", formatContext(m.context_window)));
      const priceCell = el("div");
      priceCell.appendChild(el("span", "spec-label", "Pricing"));
      priceCell.appendChild(
        el(
          "strong",
          "",
          m.input_price_per_1m !== null ? `${formatPrice(m.input_price_per_1m)} in` : formatTierLabel(m.api_pricing_tier)
        )
      );
      specRow.appendChild(ctxCell);
      specRow.appendChild(priceCell);
      card.appendChild(specRow);

      const actions = el("div", "model-card-actions");
      const detailBtn = el("button", "action-link-btn", "View profile \u2192");
      detailBtn.type = "button";
      detailBtn.addEventListener("click", () => openProfile(m));
      actions.appendChild(detailBtn);
      actions.appendChild(extLink("Docs \u2197", m.docs_url, "read-link"));

      const cmpBtn = el("button", `compare-toggle-btn${isSelected ? " is-active" : ""}`, isSelected ? "Selected \u2713" : "+ Compare");
      cmpBtn.type = "button";
      cmpBtn.addEventListener("click", () => toggleCompare(m.model_id));
      actions.appendChild(cmpBtn);
      card.appendChild(actions);

      return card;
    }

    function buildTableView(items) {
      const wrap = el("div", "models-table-wrap");
      const table = el("table", "editorial-table");
      const thead = el("thead");
      const hr = el("tr");
      ["Model", "Developer", "Country", "Categories", "License", "Context", "Input Price", "Actions"].forEach((h) => {
        hr.appendChild(el("th", "", h));
      });
      thead.appendChild(hr);
      table.appendChild(thead);

      const tbody = el("tbody");
      items.forEach((m) => {
        const isSelected = state.compareIds.includes(m.model_id);
        const tr = el("tr");

        const tdName = el("td");
        const nameBtn = el("button", "model-link-btn", m.name);
        nameBtn.type = "button";
        nameBtn.addEventListener("click", () => openProfile(m));
        tdName.appendChild(nameBtn);
        tr.appendChild(tdName);

        tr.appendChild(el("td", "", m.developer));
        tr.appendChild(el("td", "", m.country));
        tr.appendChild(el("td", "", (m.categories || []).join(", ")));
        tr.appendChild(el("td", "", m.license_name));
        tr.appendChild(el("td", "", formatContext(m.context_window)));
        tr.appendChild(el("td", "", formatPrice(m.input_price_per_1m)));

        const tdAct = el("td", "table-actions");
        const cmpBtn = el("button", `compare-toggle-btn${isSelected ? " is-active" : ""}`, isSelected ? "\u2713" : "+ Compare");
        cmpBtn.type = "button";
        cmpBtn.addEventListener("click", () => toggleCompare(m.model_id));
        tdAct.appendChild(cmpBtn);
        tr.appendChild(tdAct);

        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      return wrap;
    }

    function renderPagination(totalItems, totalPages) {
      const bar = document.getElementById("models-pagination");
      bar.textContent = "";
      if (state.pageSize === 0 || totalItems <= state.pageSize) return;

      const prev = el("button", "pill", "\u2190 Prev");
      prev.type = "button";
      prev.disabled = state.page <= 1;
      prev.addEventListener("click", () => {
        state.page -= 1;
        renderDirectory();
      });

      const info = el("span", "page-info", `Page ${state.page} of ${totalPages}`);

      const next = el("button", "pill", "Next \u2192");
      next.type = "button";
      next.disabled = state.page >= totalPages;
      next.addEventListener("click", () => {
        state.page += 1;
        renderDirectory();
      });

      bar.appendChild(prev);
      bar.appendChild(info);
      bar.appendChild(next);
    }

    function renderCompareTray() {
      const tray = document.getElementById("compare-tray");
      const chipsEl = document.getElementById("compare-chips");
      const countEl = document.getElementById("compare-tray-count");
      const goBtn = document.getElementById("compare-go-btn");

      tray.hidden = state.compareIds.length === 0;
      countEl.textContent = `${state.compareIds.length}/${MAX_COMPARE} selected for comparison`;
      goBtn.disabled = state.compareIds.length < 2;
      chipsEl.textContent = "";

      state.compareIds.forEach((id) => {
        const m = byId.get(id);
        if (!m) return;
        const chip = el("span", "compare-chip");
        chip.appendChild(document.createTextNode(`${m.name} `));
        const rm = el("button", "chip-remove", "\u00d7");
        rm.type = "button";
        rm.setAttribute("aria-label", `Remove ${m.name}`);
        rm.addEventListener("click", () => toggleCompare(id));
        chip.appendChild(rm);
        chipsEl.appendChild(chip);
      });
    }

    function renderProfile(m) {
      const root = document.getElementById("model-profile-root");
      root.textContent = "";

      const back = el("button", "pill", "\u2190 Back to Model Directory");
      back.type = "button";
      back.addEventListener("click", () => {
        state.activeModelId = null;
        window.location.hash = "models";
        nav.showDesk("models");
      });
      root.appendChild(back);

      const hero = el("div", "profile-hero");
      hero.appendChild(buildLogo(m, "model-logo-lg"));
      const heroInfo = el("div", "profile-hero-info");
      heroInfo.appendChild(el("p", "eyebrow", `${m.developer} · ${m.country} · ${m.family}`));
      heroInfo.appendChild(el("h2", "desk-title", m.name));
      heroInfo.appendChild(el("p", "desk-intro", m.overview));
      const badgeLine = el("div", "paper-badges");
      badgeLine.appendChild(el("span", "badge badge-sample", `Status: ${m.data_status}`));
      badgeLine.appendChild(el("span", "badge", `Version: ${m.version}`));
      badgeLine.appendChild(el("span", "badge", formatAccessLabel(m.access_type)));
      badgeLine.appendChild(el("span", "badge", m.license_name));
      if (m.release_date) badgeLine.appendChild(el("span", "badge", `Released ${m.release_date}`));
      heroInfo.appendChild(badgeLine);
      hero.appendChild(heroInfo);

      const isSelected = state.compareIds.includes(m.model_id);
      const cmpBtn = el(
        "button",
        `back-btn${isSelected ? " is-selected-btn" : ""}`,
        isSelected ? "Selected for Compare \u2713" : "+ Add to Compare"
      );
      cmpBtn.type = "button";
      cmpBtn.addEventListener("click", () => toggleCompare(m.model_id));
      hero.appendChild(cmpBtn);
      root.appendChild(hero);

      // Provenance strip
      const prov = el("div", "preview-notice");
      prov.appendChild(el("strong", "", "Provenance: "));
      prov.appendChild(
        document.createTextNode(
          `Last verified ${m.last_verified || "N/A"} · Data status: ${m.data_status}. ` +
          "Verify live limits, terms, and prices at the official source: "
        )
      );
      prov.appendChild(extLink(m.source_url || "Source N/A", m.source_url, "read-link"));
      root.appendChild(prov);

      // Key specs grid
      const specs = el("div", "profile-specs-grid");
      [
        ["Input Modalities", (m.input_modalities || []).join(", ") || "N/A"],
        ["Output Modalities", (m.output_modalities || []).join(", ") || "N/A"],
        ["Max Context Window", formatContext(m.context_window)],
        ["Max Input Tokens", formatNumber(m.max_input_tokens, " tokens")],
        ["Max Output Tokens", formatNumber(m.max_output_tokens, " tokens")],
        ["Input Price", formatPrice(m.input_price_per_1m)],
        ["Output Price", formatPrice(m.output_price_per_1m)],
        ["Cached Input Price", formatPrice(m.cached_input_price_per_1m)],
        ["Pricing Unit", m.pricing_unit || "N/A"],
        ["Inference Speed", m.inference_speed_note || "N/A (no comparable measurement)"],
      ].forEach(([lbl, val]) => {
        const box = el("div", "stat-box");
        box.appendChild(el("span", "stat-label", lbl));
        box.appendChild(el("strong", "profile-spec-val", val));
        specs.appendChild(box);
      });
      root.appendChild(specs);

      if (m.pricing_note) {
        root.appendChild(el("p", "muted-note", `Pricing note: ${m.pricing_note}`));
      }

      // Two-column detail sections
      const twoCol = el("div", "profile-two-col");
      const makeListSection = (title, items) => {
        const sec = el("section", "profile-card");
        sec.appendChild(el("h3", "", title));
        const ul = el("ul", "editorial-list");
        (items && items.length ? items : ["Not yet documented."]).forEach((txt) => ul.appendChild(el("li", "", txt)));
        sec.appendChild(ul);
        return sec;
      };

      twoCol.appendChild(makeListSection("Recommended Use Cases", m.use_cases));
      twoCol.appendChild(makeListSection("Supported Features", m.supported_features));
      twoCol.appendChild(makeListSection("Strengths", m.strengths));
      twoCol.appendChild(makeListSection("Limitations", m.limitations));
      root.appendChild(twoCol);

      // Release history
      const histSec = el("section", "profile-card");
      histSec.appendChild(el("h3", "", "Release History"));
      const histList = el("ul", "editorial-list");
      (m.release_history || []).forEach((ev) => {
        histList.appendChild(el("li", "", `${ev.date} — ${ev.version}: ${ev.note}`));
      });
      histSec.appendChild(histList);
      root.appendChild(histSec);

      // Python API integration snippet
      if (m.python_example) {
        const codeSec = el("section", "profile-card");
        const codeHead = el("div", "code-head");
        codeHead.appendChild(el("h3", "", "Python Integration Example"));
        const copyBtn = el("button", "pill", "Copy snippet");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", () => {
          if (navigator.clipboard) {
            navigator.clipboard.writeText(m.python_example).then(() => {
              copyBtn.textContent = "Copied!";
              setTimeout(() => (copyBtn.textContent = "Copy snippet"), 1500);
            });
          }
        });
        codeHead.appendChild(copyBtn);
        codeSec.appendChild(codeHead);
        const pre = el("pre", "code-block");
        pre.appendChild(el("code", "", m.python_example));
        codeSec.appendChild(pre);
        root.appendChild(codeSec);
      }

      // Official links
      const linksSec = el("section", "profile-card");
      linksSec.appendChild(el("h3", "", "Official Links"));
      const linkRow = el("div", "paper-links");
      linkRow.appendChild(extLink("Official Docs \u2197", m.docs_url));
      linkRow.appendChild(extLink("Model Card / Paper \u2197", m.model_card_url));
      if (m.repo_url) linkRow.appendChild(extLink("Repository \u2197", m.repo_url));
      linksSec.appendChild(linkRow);
      root.appendChild(linksSec);

      // Benchmarks linked to this model
      const bmSec = el("section", "profile-card");
      const bmHead = el("div", "code-head");
      bmHead.appendChild(el("h3", "", "Related Benchmark Results"));
      const bmBtn = el("button", "pill", "Open in Benchmarks \u2192");
      bmBtn.type = "button";
      bmBtn.addEventListener("click", () => {
        const ids = state.compareIds.includes(m.model_id)
          ? state.compareIds
          : [m.model_id, ...(m.similar_model_ids || []).slice(0, 1)];
        openBenchmarks(ids);
      });
      bmHead.appendChild(bmBtn);
      bmSec.appendChild(bmHead);
      if (!m.benchmarks || !m.benchmarks.length) {
        bmSec.appendChild(el("p", "empty-state", "No verified comparable benchmark rows attached yet (Phase 7)."));
      } else {
        const ul = el("ul", "editorial-list");
        m.benchmarks.forEach((b) => {
          const val = b.value === null || b.value === undefined ? "N/A" : `${b.value}${b.unit}`;
          ul.appendChild(
            el("li", "", `${b.benchmark_name} (${b.metric}): ${val} — Cohort: ${b.cohort} [${b.verification_status}]`)
          );
        });
        bmSec.appendChild(ul);
      }
      root.appendChild(bmSec);

      // Similar / alternative models
      const simIds = m.similar_model_ids || [];
      if (simIds.length) {
        const simSec = el("section", "profile-card");
        simSec.appendChild(el("h3", "", "Similar & Alternative Models"));
        const simRow = el("div", "similar-grid");
        simIds.forEach((sid) => {
          const other = byId.get(sid);
          if (!other) return;
          const card = el("button", "similar-card");
          card.type = "button";
          card.appendChild(buildLogo(other));
          const info = el("div");
          info.appendChild(el("strong", "", other.name));
          info.appendChild(el("span", "", `${other.developer} · ${other.country}`));
          card.appendChild(info);
          card.addEventListener("click", () => openProfile(other));
          simRow.appendChild(card);
        });
        simSec.appendChild(simRow);
        root.appendChild(simSec);
      }
    }

    function renderComparison() {
      const root = document.getElementById("model-compare-root");
      root.textContent = "";

      const topBar = el("div", "compare-header-bar");
      const back = el("button", "pill", "\u2190 Back to Directory");
      back.type = "button";
      back.addEventListener("click", () => nav.showDesk("models"));
      const bmLink = el("button", "back-btn", "Open in Benchmarks \u2192");
      bmLink.type = "button";
      bmLink.addEventListener("click", () => openBenchmarks(state.compareIds));
      topBar.appendChild(back);
      topBar.appendChild(bmLink);
      root.appendChild(topBar);

      root.appendChild(el("h2", "desk-title", "Side-by-Side Model Comparison"));
      root.appendChild(
        el(
          "p",
          "desk-intro",
          "Comparing selected models across specs, pricing, capabilities, and cohort-aware benchmark slots. Unavailable values remain N/A."
        )
      );

      const selected = state.compareIds.map((id) => byId.get(id)).filter(Boolean);
      if (selected.length < 2) {
        root.appendChild(el("p", "empty-state", "Select 2 to 4 models in the directory to compare."));
        return;
      }

      const wrap = el("div", "models-table-wrap");
      const table = el("table", "editorial-table compare-table");
      const thead = el("thead");
      const hr = el("tr");
      hr.appendChild(el("th", "", "Attribute"));
      selected.forEach((m) => {
        const th = el("th");
        th.appendChild(el("strong", "", m.name));
        th.appendChild(el("div", "th-sub", `${m.developer} · ${m.country}`));
        hr.appendChild(th);
      });
      thead.appendChild(hr);
      table.appendChild(thead);

      const rows = [
        ["Data Status", (m) => m.data_status],
        ["Version", (m) => m.version],
        ["Release Date", (m) => m.release_date || "N/A"],
        ["Categories", (m) => (m.categories || []).join(", ")],
        ["Access", (m) => formatAccessLabel(m.access_type)],
        ["License", (m) => m.license_name],
        ["Input Modalities", (m) => (m.input_modalities || []).join(", ") || "N/A"],
        ["Output Modalities", (m) => (m.output_modalities || []).join(", ") || "N/A"],
        ["Context Window", (m) => formatContext(m.context_window)],
        ["Max Output Tokens", (m) => formatNumber(m.max_output_tokens)],
        ["Input Price", (m) => formatPrice(m.input_price_per_1m)],
        ["Output Price", (m) => formatPrice(m.output_price_per_1m)],
        ["Cached Price", (m) => formatPrice(m.cached_input_price_per_1m)],
        ["Pricing Unit", (m) => m.pricing_unit || "N/A"],
        ["Supported Features", (m) => (m.supported_features || []).join(", ") || "N/A"],
        ["Inference Speed", (m) => m.inference_speed_note || "N/A"],
        ["Benchmark Slots", (m) => {
          if (!m.benchmarks || !m.benchmarks.length) return "N/A (no cohort attached)";
          return m.benchmarks
            .map((b) => `${b.benchmark_name}: ${b.value === null ? "N/A" : `${b.value}${b.unit}`} [${b.verification_status}]`)
            .join("; ");
        }],
        ["Task Suitability", (m) => m.task_suitability || "N/A"],
        ["Last Verified", (m) => m.last_verified || "N/A"],
      ];

      const tbody = el("tbody");
      rows.forEach(([label, fn]) => {
        const tr = el("tr");
        tr.appendChild(el("td", "attr-col", label));
        selected.forEach((m) => tr.appendChild(el("td", "", fn(m))));
        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      wrap.appendChild(table);
      root.appendChild(wrap);
    }

    function renderBenchmarks() {
      const root = document.getElementById("benchmarks-root");
      root.textContent = "";

      const selected = state.compareIds.map((id) => byId.get(id)).filter(Boolean);
      const subtitle = selected.length
        ? `Linked models from comparison: ${selected.map((m) => m.name).join(", ")}`
        : "Select 2–4 models inside the Models tab to inspect them side by side here.";
      root.appendChild(el("p", "desk-intro", subtitle));

      const notice = el("div", "preview-notice");
      notice.appendChild(el("strong", "", "Strict comparability policy (Phase 7): "));
      notice.appendChild(
        document.createTextNode(
          "No scores are fabricated or mixed across incompatible harnesses, splits, or effort settings. " +
          "Verified published cohorts will populate automatically when Phase 7 ingestion is built."
        )
      );
      root.appendChild(notice);

      const pool = selected.length ? selected : models.filter((m) => (m.benchmarks || []).length);
      const wrap = el("div", "models-table-wrap");
      const table = el("table", "editorial-table");
      const thead = el("thead");
      const hr = el("tr");
      ["Model", "Benchmark", "Metric", "Score", "Cohort", "Status", "Source"].forEach((h) => hr.appendChild(el("th", "", h)));
      thead.appendChild(hr);
      table.appendChild(thead);

      const tbody = el("tbody");
      let rowCount = 0;
      pool.forEach((m) => {
        const bms = m.benchmarks && m.benchmarks.length ? m.benchmarks : [null];
        bms.forEach((b) => {
          rowCount += 1;
          const tr = el("tr");
          tr.appendChild(el("td", "", m.name));
          if (!b) {
            tr.appendChild(el("td", "", "No cohort attached yet"));
            tr.appendChild(el("td", "", "N/A"));
            tr.appendChild(el("td", "", "N/A"));
            tr.appendChild(el("td", "", "N/A"));
            tr.appendChild(el("td", "", "pending"));
            tr.appendChild(el("td", "", "N/A"));
          } else {
            tr.appendChild(el("td", "", b.benchmark_name));
            tr.appendChild(el("td", "", `${b.metric} (${b.direction} is better)`));
            tr.appendChild(el("td", "", b.value === null ? "N/A" : `${b.value}${b.unit}`));
            tr.appendChild(el("td", "", b.cohort));
            tr.appendChild(el("td", "", b.verification_status));
            const tdSrc = el("td");
            tdSrc.appendChild(extLink("Source \u2197", b.source_url));
            tr.appendChild(tdSrc);
          }
          tbody.appendChild(tr);
        });
      });

      if (!rowCount) {
        root.appendChild(el("p", "empty-state", "No benchmark cohorts loaded yet."));
        return;
      }

      table.appendChild(tbody);
      wrap.appendChild(table);
      root.appendChild(wrap);

      const goModels = el("button", "back-btn", "Choose Models to Compare");
      goModels.type = "button";
      goModels.style.marginTop = "16px";
      goModels.addEventListener("click", () => nav.showDesk("models"));
      root.appendChild(goModels);
    }

    // Bind controls
    document.getElementById("models-search").addEventListener("input", (e) => {
      state.query = e.target.value;
      state.page = 1;
      renderDirectory();
    });
    const bindSelect = (id, key) => {
      document.getElementById(id).addEventListener("change", (e) => {
        state[key] = e.target.value;
        state.page = 1;
        renderDirectory();
      });
    };
    bindSelect("filter-developer", "developer");
    bindSelect("filter-country", "country");
    bindSelect("filter-license", "licenseType");
    bindSelect("filter-tier", "pricingTier");
    bindSelect("filter-context", "contextBucket");
    bindSelect("filter-price", "priceBucket");
    bindSelect("filter-year", "releaseYear");
    bindSelect("models-sort", "sort");
    document.getElementById("models-pagesize").addEventListener("change", (e) => {
      state.pageSize = Number(e.target.value);
      state.page = 1;
      renderDirectory();
    });

    document.getElementById("models-reset-filters").addEventListener("click", () => {
      state.category = "All";
      state.developer = "";
      state.country = "";
      state.licenseType = "";
      state.pricingTier = "";
      state.contextBucket = "";
      state.priceBucket = "";
      state.releaseYear = "";
      state.query = "";
      state.page = 1;
      document.getElementById("models-search").value = "";
      [
        "filter-developer",
        "filter-country",
        "filter-license",
        "filter-tier",
        "filter-context",
        "filter-price",
        "filter-year",
      ].forEach((id) => (document.getElementById(id).value = ""));
      catBar.querySelectorAll(".pill").forEach((b) => b.classList.toggle("is-active", b.dataset.category === "All"));
      renderDirectory();
    });

    const gridBtn = document.getElementById("view-grid-btn");
    const tableBtn = document.getElementById("view-table-btn");
    gridBtn.addEventListener("click", () => {
      state.view = "grid";
      gridBtn.classList.add("is-active");
      tableBtn.classList.remove("is-active");
      renderDirectory();
    });
    tableBtn.addEventListener("click", () => {
      state.view = "table";
      tableBtn.classList.add("is-active");
      gridBtn.classList.remove("is-active");
      renderDirectory();
    });

    document.getElementById("compare-go-btn").addEventListener("click", openCompare);
    document.getElementById("compare-clear-btn").addEventListener("click", () => {
      state.compareIds = [];
      renderCompareTray();
      renderDirectory();
    });

    // Expose safe hash navigation hook
    function handleHash() {
      const hash = window.location.hash.replace(/^#/, "");
      if (hash.startsWith("model/")) {
        const slug = decodeURIComponent(hash.slice("model/".length));
        const model = bySlug.get(slug);
        if (model) {
          state.activeModelId = model.model_id;
          nav.showCustomView("desk-model-profile", "models");
          renderProfile(model);
        }
      } else if (hash.startsWith("compare=")) {
        const ids = hash.slice("compare=".length).split(",").map(decodeURIComponent).filter((id) => byId.has(id)).slice(0, MAX_COMPARE);
        if (ids.length >= 2) {
          state.compareIds = ids;
          renderCompareTray();
          nav.showCustomView("desk-model-compare", "models");
          renderComparison();
        }
      } else if (hash.startsWith("benchmarks")) {
        nav.showCustomView("desk-benchmarks", "benchmarks");
        renderBenchmarks();
      }
    }

    window.addEventListener("hashchange", handleHash);
    renderDirectory();
    renderCompareTray();
    renderBenchmarks();
    handleHash();

    return { renderBenchmarks, renderDirectory };
  }

  window.initNeuralTimesModels = initModelsDesk;
})();
