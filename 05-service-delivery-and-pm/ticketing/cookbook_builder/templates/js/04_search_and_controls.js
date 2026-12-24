  function mountInlineCircleCreator(container, placeholder, maxLen, onSubmit) {
    if (!container || container.querySelector(".edu-circle-icon")) return;
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "edu-circle-icon";
    btn.innerHTML = PLUS_SVG;
    btn.title = placeholder;
    btn.setAttribute("aria-label", placeholder);
    btn.onclick = function () {
      var wrap = document.createElement("span");
      wrap.className = "edu-inline-create";
      var inp = document.createElement("input");
      inp.type = "text";
      inp.className = "edu-inline-create-input";
      inp.placeholder = placeholder;
      if (maxLen) inp.maxLength = maxLen;
      var cancelled = false;
      function restore() {
        if (wrap.parentNode) wrap.replaceWith(btn);
      }
      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
          cancelled = true;
          restore();
        } else if (ev.key === "Enter") {
          ev.preventDefault();
          var v = inp.value.trim();
          if (!v) { restore(); return; }
          inp.disabled = true;
          onSubmit(v, function (errMsg) {
            inp.disabled = false;
            if (errMsg) { alert(errMsg); inp.focus(); }
            else restore();
          });
        }
      });
      inp.addEventListener("blur", function () {
        if (!cancelled && !inp.disabled && !inp.value.trim()) restore();
      });
      wrap.appendChild(inp);
      btn.replaceWith(wrap);
      inp.focus();
    };
    container.appendChild(btn);
  }

  function submitCookbookJson(endpoint, bodyObj, onSuccess, done) {
    fetch(endpoint, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyObj)
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(onSuccess)
      .catch(function (err) { done(err.message); });
  }

  function injectTopTabPlus() {
    var list = document.querySelector(".md-tabs__list");
    if (!list || !canEdit) return;
    var existing = list.querySelector(".edu-top-plus-slot");
    if (existing) existing.remove();
    list.querySelectorAll(".edu-tab-del").forEach(function (el) { el.remove(); });
    var cTabs = customTabSlugSet();
    Array.prototype.slice.call(list.querySelectorAll(".md-tabs__item")).forEach(function (item) {
      var a = item.querySelector("a.md-tabs__link");
      if (!a) return;
      var href = a.getAttribute("href") || "";
      var seg = href.replace(/^https?:\/\/[^/]+/, "").replace(/^\/cookbook\/?/, "").replace(/\/.*$/, "");
      if (seg && cTabs.has(seg)) {
        item.classList.add("edu-custom-tab-item");
        var delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "edu-tab-del";
        delBtn.innerHTML = DELETE_SVG;
        delBtn.title = "Delete tab";
        delBtn.setAttribute("aria-label", "Delete tab " + (a.textContent || seg).trim());
        delBtn.onclick = function (ev) {
          ev.preventDefault();
          ev.stopPropagation();
          deleteCustomTab(seg, (a.textContent || "").trim());
        };
        item.appendChild(delBtn);
      }
    });
    if (tabSummary && tabSummary.tab_count >= tabSummary.max_tabs) return;
    var li = document.createElement("li");
    li.className = "md-tabs__item edu-top-plus-slot";
    mountInlineCircleCreator(li, "New tab name...", (tabSummary && tabSummary.max_tab_title_len) || 22, function (title, done) {
      submitCookbookJson("/cookbook-api/create-tab", { title: title }, function (res) {
        window.location.href = res.url || ("/cookbook/" + res.slug + "/");
      }, done);
    });
    list.insertBefore(li, list.firstChild);
  }

  function injectRailPagePlus() {
    var nav = document.querySelector(".md-sidebar--primary .md-nav--primary");
    if (!nav || !canEdit) return;
    var oldTop = nav.querySelector(".edu-rail-top");
    if (oldTop) oldTop.remove();
    nav.querySelectorAll(".edu-rail-del").forEach(function (el) { el.remove(); });
    var cPages = customPagePathSet();
    Array.prototype.slice.call(nav.querySelectorAll("a.md-nav__link")).forEach(function (a) {
      var href = a.getAttribute("href") || "";
      var rel = "";
      try {
        rel = new URL(href, window.location.href).pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
      } catch (_e) {
        rel = "";
      }
      if (!rel) return;
      var cand = rel.endsWith(".html") ? rel.slice(0, -5) + ".md" : rel + ".md";
      if (!cPages.has(cand)) return;
      var parentItem = a.closest(".md-nav__item");
      if (!parentItem) return;
      var row = a.parentElement;
      if (!row || !row.classList.contains("edu-rail-item-row")) {
        row = document.createElement("div");
        row.className = "edu-rail-item-row";
        a.parentNode.insertBefore(row, a);
        row.appendChild(a);
      }
      var delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "edu-rail-del";
      delBtn.innerHTML = DELETE_SVG;
      delBtn.title = "Delete page";
      delBtn.setAttribute("aria-label", "Delete page " + (a.textContent || cand).trim());
      delBtn.onclick = function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        deleteCustomPage(cand, (a.textContent || "").trim());
      };
      row.appendChild(delBtn);
    });
    var mdPath = resolveCurrentMarkdownPath();
    if (!mdPath || mdPath === "index.md") return;
    var top = document.createElement("div");
    top.className = "edu-rail-top";
    mountInlineCircleCreator(top, "Page title...", 60, function (title, done) {
      submitCookbookJson("/cookbook-api/create", { section: resolveActiveSectionSlug(), title: title }, function (res) {
        window.location.href = "/cookbook/" + res.path.replace(/\.md$/, "/");
      }, done);
    });
    nav.insertBefore(top, nav.firstChild);
  }

  var COOKBOOK_RELOAD_STATE_KEY = "eduoss_cookbook_reload_state_v1";

  function saveReloadPositionAndReload() {
    try {
      var scrollerEl = document.querySelector(".edu-cards-scroll");
      var searchEl = document.querySelector(".edu-filter-bar input[type='search']");
      var allCards = document.querySelectorAll(".edu-rcard");
      var openKeys = [];
      Array.prototype.forEach.call(allCards, function (el) {
        if (!el.classList.contains("is-collapsed")) {
          var tEl = el.querySelector(".edu-rcard-title");
          openKeys.push(el.id ? ("id:" + el.id) : ("title:" + ((tEl && tEl.textContent) || "").trim()));
        }
      });
      var jumpedEl = document.querySelector(".edu-rcard[data-edu-jumped='1']");
      window.sessionStorage.setItem(COOKBOOK_RELOAD_STATE_KEY, JSON.stringify({
        path: window.location.pathname,
        windowScrollY: window.scrollY || document.documentElement.scrollTop || 0,
        scrollerScrollTop: scrollerEl ? scrollerEl.scrollTop : 0,
        openKeys: openKeys,
        jumpedKey: jumpedEl ? (jumpedEl.id ? ("id:" + jumpedEl.id) : ("title:" + ((jumpedEl.querySelector(".edu-rcard-title") || {}).textContent || "").trim())) : "",
        hasCards: allCards.length > 0,
        searchQuery: searchEl ? searchEl.value : "",
        savedAt: Date.now()
      }));
    } catch (_e) {}
    window.location.reload();
  }

  function consumeReloadPosition() {
    try {
      var raw = window.sessionStorage.getItem(COOKBOOK_RELOAD_STATE_KEY);
      if (!raw) return null;
      var st = JSON.parse(raw);
      if (!st || (Date.now() - (st.savedAt || 0)) > 30000) {
        window.sessionStorage.removeItem(COOKBOOK_RELOAD_STATE_KEY);
        return null;
      }
      if (st.path !== window.location.pathname) return null;
      window.sessionStorage.removeItem(COOKBOOK_RELOAD_STATE_KEY);
      return st;
    } catch (_e) {
      return null;
    }
  }

  function createSectionSearchController(opts) {
    var inputEl = opts.inputEl;
    var countChipEl = opts.countChipEl;
    var scrollerEl = opts.scrollerEl;
    var items = opts.items || [];
    var onUpdate = opts.onUpdate || function () {};
    var onExpand = opts.onExpand || function () {};
    var preSearchOpen = null;
    var emptyEl = document.createElement("div");
    emptyEl.className = "edu-search-empty";
    emptyEl.style.display = "none";
    scrollerEl.appendChild(emptyEl);

    function tokenize(raw) {
      return String(raw || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
    }

    function escapeRegex(s) {
      return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }

    function clearHighlights(root) {
      Array.prototype.slice.call(root.querySelectorAll("mark.edu-search-hit")).forEach(function (mk) {
        var parent = mk.parentNode;
        if (!parent) return;
        parent.replaceChild(document.createTextNode(mk.textContent || ""), mk);
        parent.normalize();
      });
    }

    function highlightElement(root, regex) {
      if (!regex) return;
      var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
        acceptNode: function (node) {
          if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
          var p = node.parentElement;
          if (!p) return NodeFilter.FILTER_REJECT;
          if (p.closest("svg, script, style, .edu-rcard-actions, .edu-dates-line, .edu-mermaid-wrap")) {
            return NodeFilter.FILTER_REJECT;
          }
          return NodeFilter.FILTER_ACCEPT;
        }
      });
      var textNodes = [];
      var curNode;
      while ((curNode = walker.nextNode())) textNodes.push(curNode);
      textNodes.forEach(function (tn) {
        var val = tn.nodeValue || "";
        regex.lastIndex = 0;
        if (!regex.test(val)) return;
        regex.lastIndex = 0;
        var frag = document.createDocumentFragment();
        var lastIdx = 0;
        var m;
        while ((m = regex.exec(val)) !== null) {
          if (m.index > lastIdx) frag.appendChild(document.createTextNode(val.slice(lastIdx, m.index)));
          var mk = document.createElement("mark");
          mk.className = "edu-search-hit";
          mk.textContent = m[0];
          frag.appendChild(mk);
          lastIdx = m.index + m[0].length;
          if (m[0].length === 0) break;
        }
        if (lastIdx < val.length) frag.appendChild(document.createTextNode(val.slice(lastIdx)));
        if (tn.parentNode) tn.parentNode.replaceChild(frag, tn);
      });
    }

    function scoreItem(item, phrase, tokens) {
      for (var i = 0; i < tokens.length; i++) {
        if (item.text.indexOf(tokens[i]) === -1) return 0;
      }
      var score = 1;
      var allInTitle = true;
      for (var j = 0; j < tokens.length; j++) {
        if (item.titleLower.indexOf(tokens[j]) !== -1) score += 14;
        else allInTitle = false;
      }
      if (item.titleLower.indexOf(phrase) !== -1) score += 100;
      else if (allInTitle) score += 45;
      if (item.text.indexOf(phrase) !== -1) score += 15;
      if (item.isIndex) score = Math.max(1, score - 25);
      return score;
    }

    function restoreOrder() {
      items.slice().sort(function (a, b) { return a.index - b.index; }).forEach(function (c) {
        scrollerEl.insertBefore(c.el, emptyEl);
      });
    }

    function filterTableRows(item, tokens) {
      var tables = item.bodyEl ? item.bodyEl.querySelectorAll("table") : [];
      if (!tables.length) return;
      var titleAllMatch = tokens.every(function (t) { return item.titleLower.indexOf(t) !== -1; });
      var perTable = [];
      var totalMatched = 0;
      Array.prototype.forEach.call(tables, function (tbl) {
        var wrap = tbl.closest(".md-typeset__scrollwrap") || tbl;
        var rows = tbl.querySelectorAll("tbody tr");
        var matchedRows = 0;
        Array.prototype.forEach.call(rows, function (tr) {
          if (!tokens.length || titleAllMatch) {
            tr.style.display = "";
            matchedRows++;
            return;
          }
          var rt = (tr.textContent || "").toLowerCase();
          var hit = tokens.every(function (t) { return rt.indexOf(t) !== -1; });
          tr.style.display = hit ? "" : "none";
          if (hit) matchedRows++;
        });
        totalMatched += matchedRows;
        perTable.push({ wrap: wrap, rows: rows, matched: matchedRows });
      });
      perTable.forEach(function (info) {
        if (!tokens.length || titleAllMatch) {
          info.wrap.style.display = "";
        } else if (totalMatched === 0) {
          info.wrap.style.display = "";
          Array.prototype.forEach.call(info.rows, function (tr) { tr.style.display = ""; });
        } else {
          info.wrap.style.display = info.matched > 0 ? "" : "none";
        }
      });
    }

    function apply(rawQuery) {
      var phrase = String(rawQuery || "").trim().toLowerCase();
      var tokens = tokenize(phrase);
      clearHighlights(scrollerEl);

      if (!tokens.length) {
        restoreOrder();
        items.forEach(function (c, i) {
          c.el.style.display = "";
          filterTableRows(c, []);
          var shouldOpen = preSearchOpen ? Boolean(preSearchOpen[i]) : (i === 0);
          c.el.classList.toggle("is-collapsed", !shouldOpen);
          c.btn.textContent = shouldOpen ? "Collapse" : "Expand";
        });
        preSearchOpen = null;
        emptyEl.style.display = "none";
        if (countChipEl) {
          countChipEl.textContent = "All (" + items.length + ")";
          countChipEl.title = "";
          countChipEl.classList.add("active");
        }
        onUpdate();
        return;
      }

      if (!preSearchOpen) {
        preSearchOpen = items.map(function (c) { return !c.el.classList.contains("is-collapsed"); });
      }

      var scored = [];
      items.forEach(function (c) {
        var sc = scoreItem(c, phrase, tokens);
        if (sc > 0) scored.push({ item: c, score: sc });
        else {
          c.el.style.display = "none";
          filterTableRows(c, []);
        }
      });

      scored.sort(function (a, b) {
        return b.score !== a.score ? (b.score - a.score) : (a.item.index - b.item.index);
      });

      var autoExpand = scored.length <= 4;
      var hlRegex = new RegExp("(" + tokens.slice().sort(function (a, b) { return b.length - a.length; }).map(escapeRegex).join("|") + ")", "gi");

      scored.forEach(function (entry) {
        var c = entry.item;
        scrollerEl.insertBefore(c.el, emptyEl);
        c.el.style.display = "";
        filterTableRows(c, tokens);
        c.el.classList.toggle("is-collapsed", !autoExpand);
        c.btn.textContent = autoExpand ? "Collapse" : "Expand";
        if (autoExpand) onExpand(c.el);
        highlightElement(c.el, hlRegex);
      });

      if (scored.length === 0) {
        emptyEl.textContent = 'No sections match "' + String(rawQuery || "").trim() + '". Press Esc or click the count pill to reset.';
        emptyEl.style.display = "";
      } else {
        emptyEl.style.display = "none";
      }

      if (countChipEl) {
        countChipEl.textContent = scored.length + " of " + items.length;
        countChipEl.title = "Click to clear search";
        countChipEl.classList.toggle("active", scored.length > 0);
      }
      scrollerEl.scrollTop = 0;
      onUpdate();
    }

    function clear() {
      if (inputEl) inputEl.value = "";
      apply("");
    }

    if (countChipEl) {
      countChipEl.onclick = function () {
        if (inputEl && inputEl.value.trim()) clear();
      };
    }

    if (inputEl) {
      var debounceTimer = null;
      inputEl.addEventListener("input", function () {
        if (debounceTimer) window.clearTimeout(debounceTimer);
        debounceTimer = window.setTimeout(function () { apply(inputEl.value); }, 60);
      });
      inputEl.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape" && inputEl.value) {
          ev.preventDefault();
          clear();
        }
      });
    }

    return { apply: apply, clear: clear, isActive: function () { return Boolean(inputEl && inputEl.value.trim()); } };
  }

  function formatShortDate(isoStr) {
    if (!isoStr) return "";
    try {
      var dt = new Date(isoStr);
      if (isNaN(dt.getTime())) return "";
      return dt.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
    } catch (_e) {
      return "";
    }
  }

  function mountCycleRunControl(metaRow, article, mdPath) {
    if (!metaRow || !article || !mdPath || !canEdit) return null;
    if (!article.querySelector("ul.task-list li.task-list-item")) return null;
    var existing = metaRow.querySelector(".edu-cycle-wrap");
    if (existing) return existing;

    var wrap = document.createElement("span");
    wrap.className = "edu-cycle-wrap";

    var activeLink = document.createElement("a");
    activeLink.className = "edu-cycle-link";
    activeLink.target = "_blank";
    activeLink.rel = "noopener noreferrer";
    activeLink.style.display = "none";

    var startBtn = document.createElement("button");
    startBtn.type = "button";
    startBtn.className = "edu-cycle-btn";
    startBtn.textContent = "Start Cycle";
    startBtn.title = "Instantiate this pre-approved checklist as a tracked Frappe/Kanban cycle ticket";

    function renderRuns(runs) {
      if (!Array.isArray(runs) || !runs.length) {
        activeLink.style.display = "none";
        startBtn.textContent = "Start Cycle";
        return;
      }
      var latest = runs[0];
      activeLink.href = latest.frappe_ticket_url || "/kanban/";
      activeLink.textContent = "Cycle: " + (latest.cycle_label || "Active") + " · #" + (latest.frappe_ticket_id || "") + " ↗";
      activeLink.title = "Open active Frappe/Kanban cycle ticket (template rev " + (latest.template_revision || 0) + ")";
      activeLink.style.display = "inline-flex";
      startBtn.textContent = "+ Cycle";
    }

    startBtn.onclick = function () {
      if (wrap.querySelector(".edu-cycle-form")) return;
      startBtn.style.display = "none";
      var form = document.createElement("span");
      form.className = "edu-cycle-form";
      var inp = document.createElement("input");
      inp.type = "text";
      inp.className = "edu-cycle-input";
      inp.maxLength = 48;
      inp.placeholder = "Cycle (e.g. IP-FY27)";
      inp.setAttribute("aria-label", "Cycle label");
      form.appendChild(inp);
      wrap.appendChild(form);
      inp.focus();

      fetch("/cookbook-api/cycle-runs?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : {}; })
        .then(function (info) {
          if (info && info.default_cycle && !inp.value) {
            inp.value = info.default_cycle;
            inp.select();
          }
          if (info && Array.isArray(info.runs)) renderRuns(info.runs);
        })
        .catch(function () {});

      function closeForm() {
        form.remove();
        startBtn.style.display = "";
      }

      inp.addEventListener("keydown", function (ev) {
        if (ev.key === "Escape") {
          ev.preventDefault();
          closeForm();
          return;
        }
        if (ev.key !== "Enter") return;
        ev.preventDefault();
        var lbl = inp.value.trim();
        if (!lbl) return;
        inp.disabled = true;
        fetch("/cookbook-api/cycle-run", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: mdPath, cycle_label: lbl })
        })
          .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
          .then(function (res) {
            renderRuns([{
              cycle_label: res.cycle_label,
              frappe_ticket_id: res.ticket_id,
              frappe_ticket_url: res.ticket_url,
              template_revision: res.template_revision
            }]);
            closeForm();
          })
          .catch(function (err) {
            inp.disabled = false;
            inp.title = err.message;
            inp.style.borderColor = "#dc2626";
            inp.focus();
          });
      });

      inp.addEventListener("blur", function () {
        if (!inp.disabled) closeForm();
      });
    };

    wrap.appendChild(activeLink);
    wrap.appendChild(startBtn);
    wrap._renderRuns = renderRuns;
    var datesNode = metaRow.querySelector(".edu-page-dates");
    if (datesNode) metaRow.insertBefore(wrap, datesNode);
    else metaRow.appendChild(wrap);
    return wrap;
  }

  function applySubtleDates(el, meta) {
    if (!el || !meta) return;
    var createdTxt = formatShortDate(meta.created_at_utc);
    var updatedTxt = meta.updated_at_utc ? formatShortDate(meta.updated_at_utc) : "";
    var parts = [];
    if (createdTxt) {
      parts.push("Created " + createdTxt + (!updatedTxt && meta.created_by ? " by " + meta.created_by : ""));
    }
    if (updatedTxt) {
      parts.push("Updated " + updatedTxt + (meta.updated_by ? " by " + meta.updated_by : ""));
    }
    if (!parts.length) {
      el.style.display = "none";
      return;
    }
    el.textContent = parts.join(" · ");
    var tips = [];
    if (meta.created_at_utc) tips.push("Created: " + meta.created_at_utc + (meta.created_by ? " (" + meta.created_by + ")" : ""));
    if (meta.updated_at_utc) tips.push("Updated: " + meta.updated_at_utc + (meta.updated_by ? " (" + meta.updated_by + ")" : ""));
    if (typeof meta.edit_count === "number" && meta.edit_count > 0) tips.push(meta.edit_count + (meta.edit_count === 1 ? " edit" : " edits"));
    if (tips.length) el.title = tips.join("\n");
    el.style.display = "";
  }

