  var activeTopBtnCleanup = null;
  function mountGutterTopButton(anchorEl, opts) {
    if (activeTopBtnCleanup) {
      activeTopBtnCleanup();
      activeTopBtnCleanup = null;
    }
    Array.prototype.forEach.call(document.querySelectorAll(".eduoss-top-btn"), function (el) { el.remove(); });
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "eduoss-top-btn";
    btn.title = "Back to top";
    btn.setAttribute("aria-label", "Back to top");
    btn.innerHTML = TOP_SCROLL_SVG;
    document.body.appendChild(btn);

    var scrollerEl = opts && opts.scroller ? opts.scroller : null;
    var threshold = (opts && typeof opts.threshold === "number") ? opts.threshold : (scrollerEl ? 140 : 180);
    if (!scrollerEl) btn.classList.add("eduoss-top-btn--bottom");

    function syncPosition() {
      var ref = anchorEl && document.body.contains(anchorEl) ? anchorEl : document.querySelector(".md-content__inner.md-typeset");
      if (scrollerEl && document.body.contains(scrollerEl)) {
        var sr = scrollerEl.getBoundingClientRect();
        var visTop = Math.max(0, sr.top) + 6;
        var visBot = Math.min(window.innerHeight, sr.bottom) - 44;
        if (visBot > visTop + 40) {
          btn.style.top = Math.round((visTop + visBot) / 2) + "px";
        }
        if (!ref || window.innerWidth <= 1180) {
          btn.style.left = "";
          btn.style.right = "10px";
          return;
        }
        var rect = ref.getBoundingClientRect();
        var gutterLeft = Math.round(rect.right + 14);
        if (gutterLeft + 36 <= window.innerWidth) {
          btn.style.left = gutterLeft + "px";
          btn.style.right = "auto";
        } else {
          btn.style.left = "";
          btn.style.right = "12px";
        }
        return;
      }
      if (ref) {
        var aRect = ref.getBoundingClientRect();
        btn.style.left = Math.round(aRect.left + aRect.width / 2) + "px";
      } else {
        btn.style.left = "50%";
      }
    }

    function syncVisibility() {
      var y = scrollerEl
        ? scrollerEl.scrollTop
        : (window.scrollY || document.documentElement.scrollTop || 0);
      btn.classList.toggle("is-visible", y > threshold);
    }

    function onSync() {
      syncPosition();
      syncVisibility();
    }

    btn.onclick = function () {
      if (opts && typeof opts.onClick === "function") {
        opts.onClick();
      } else if (scrollerEl) {
        scrollerEl.scrollTo({ top: 0, behavior: "smooth" });
      } else {
        window.scrollTo({ top: 0, behavior: "smooth" });
      }
    };

    var scrollTarget = scrollerEl || window;
    scrollTarget.addEventListener("scroll", syncVisibility, { passive: true });
    if (scrollerEl) window.addEventListener("scroll", syncPosition, { passive: true });
    window.addEventListener("resize", onSync, { passive: true });
    onSync();

    activeTopBtnCleanup = function () {
      scrollTarget.removeEventListener("scroll", syncVisibility);
      if (scrollerEl) window.removeEventListener("scroll", syncPosition);
      window.removeEventListener("resize", onSync);
      btn.remove();
    };
    return { el: btn, sync: onSync };
  }

  function upgradePageCardsAndHeader(mdPath) {
    document.querySelectorAll('.md-nav--secondary label.md-nav__title[for="__toc"]').forEach(function (lbl) {
      lbl.textContent = "Topics";
    });
    var article = document.querySelector(".md-content__inner.md-typeset");
    if (!article) return;
    var h1 = article.querySelector("h1");
    var headRow = article.querySelector(".edu-page-head-row");
    var pageMetaRow = headRow ? headRow.querySelector(".edu-page-meta-row") : null;
    var pageDatesEl = headRow ? headRow.querySelector(".edu-page-dates") : null;
    var createdHead = false;
    if (h1 && !headRow) {
      createdHead = true;
      headRow = document.createElement("div");
      headRow.className = "edu-page-head-row";
      var leftBox = document.createElement("div");
      h1.parentNode.insertBefore(headRow, h1);
      leftBox.appendChild(h1);
      pageMetaRow = document.createElement("div");
      pageMetaRow.className = "edu-page-meta-row";
      pageDatesEl = document.createElement("div");
      pageDatesEl.className = "edu-dates-line edu-page-dates";
      pageDatesEl.style.display = "none";
      pageMetaRow.appendChild(pageDatesEl);
      leftBox.appendChild(pageMetaRow);
      headRow.appendChild(leftBox);
    }
    if (headRow && canEdit && mdPath && !headRow.querySelector(".edu-page-actions")) {
      var acts = document.createElement("div");
      acts.className = "edu-page-actions";
      var lockPillEl = document.createElement("span");
      lockPillEl.className = "edu-lock-pill";
      lockPillEl.style.display = "none";
      var edBtnEl = document.createElement("button");
      edBtnEl.type = "button";
      edBtnEl.className = "edu-btn edu-edit-page-btn";
      edBtnEl.textContent = "Edit Page";
      edBtnEl.onclick = function () { openEditor(mdPath, false); };
      var addBtnEl = document.createElement("button");
      addBtnEl.type = "button";
      addBtnEl.className = "edu-btn edu-btn-primary edu-add-recipe-btn";
      addBtnEl.textContent = "+ Add Recipe";
      addBtnEl.onclick = function () { openEditor(mdPath, true); };
      acts.appendChild(lockPillEl);
      acts.appendChild(edBtnEl);
      acts.appendChild(addBtnEl);

      var cPages = customPagePathSet();
      var cTabs = customTabSlugSet();
      var tabSlug = mdPath.endsWith("/index.md") ? mdPath.slice(0, -"/index.md".length) : "";
      var h1Txt = ((headRow.querySelector("h1") || {}).textContent || "").trim();
      if (cPages.has(mdPath)) {
        var delPageBtn = document.createElement("button");
        delPageBtn.type = "button";
        delPageBtn.className = "edu-btn edu-btn-danger";
        delPageBtn.textContent = "Delete Page";
        delPageBtn.onclick = function () { deleteCustomPage(mdPath, h1Txt); };
        acts.appendChild(delPageBtn);
      } else if (tabSlug && cTabs.has(tabSlug)) {
        var delTabBtn = document.createElement("button");
        delTabBtn.type = "button";
        delTabBtn.className = "edu-btn edu-btn-danger";
        delTabBtn.textContent = "Delete Tab";
        delTabBtn.onclick = function () { deleteCustomTab(tabSlug, h1Txt); };
        acts.appendChild(delTabBtn);
      }
      headRow.appendChild(acts);
    }
    var cycleWrap = mountCycleRunControl(pageMetaRow, article, mdPath);

    if (createdHead && headRow && mdPath) {
      var wasLockedByOther = false;
      var baselineRev = null;
      function pollPageLock() {
        if (!document.body.contains(headRow)) {
          if (activeLockPollTimer) { window.clearInterval(activeLockPollTimer); activeLockPollTimer = null; }
          return;
        }
        if (document.querySelector(".edu-edit-modal-backdrop")) return;
        fetch("/cookbook-api/lock?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" })
          .then(function (r) { return r.ok ? r.json() : { locked: false }; })
          .then(function (st) {
            var blocked = Boolean(st && st.locked && !st.is_mine);
            var rev = st && typeof st.revision === "number" ? st.revision : 0;
            if (baselineRev === null) baselineRev = rev;
            if ((wasLockedByOther && !blocked) || rev > baselineRev) {
              wasLockedByOther = false;
              baselineRev = rev;
              saveReloadPositionAndReload();
              return;
            }
            wasLockedByOther = blocked;
            if (st && st.page_meta && pageDatesEl) applySubtleDates(pageDatesEl, st.page_meta);
            if (st && Array.isArray(st.cycle_runs)) {
              var cw = headRow.querySelector(".edu-cycle-wrap") || cycleWrap;
              if (cw && typeof cw._renderRuns === "function") cw._renderRuns(st.cycle_runs);
            }
            if (st && st.sections && typeof st.sections === "object") {
              var sectionCards = Array.prototype.slice.call(article.querySelectorAll(".edu-rcard[data-section-key]"));
              Object.keys(st.sections).forEach(function (secKey) {
                var cEl = sectionCards.find(function (el) {
                  return el.getAttribute("data-section-key") === secKey;
                });
                if (!cEl) return;
                var dEl = cEl.querySelector(".edu-card-dates");
                if (!dEl) {
                  var infoBox = cEl.querySelector(".edu-rcard-top > div");
                  if (infoBox) {
                    dEl = document.createElement("div");
                    dEl.className = "edu-dates-line edu-card-dates";
                    infoBox.appendChild(dEl);
                  }
                }
                if (dEl) applySubtleDates(dEl, st.sections[secKey]);
              });
            }
            var edBtn = headRow.querySelector(".edu-edit-page-btn");
            var addBtn = headRow.querySelector(".edu-add-recipe-btn");
            var lockPill = headRow.querySelector(".edu-lock-pill");
            if (edBtn && addBtn && lockPill) {
              edBtn.disabled = blocked;
              addBtn.disabled = blocked;
              edBtn.classList.toggle("is-locked", blocked);
              addBtn.classList.toggle("is-locked", blocked);
              if (blocked) {
                lockPill.innerHTML = '<span class="edu-lock-dot" aria-hidden="true"></span>Editing: ' + escHtml(st.holder || "another user");
                lockPill.style.display = "inline-flex";
              } else {
                lockPill.style.display = "none";
              }
            }
          })
          .catch(function () {});
      }
      if (activeLockPollTimer) window.clearInterval(activeLockPollTimer);
      pollPageLock();
      activeLockPollTimer = window.setInterval(pollPageLock, 5000);
    }

    if (!mdPath || mdPath === "index.md") {
      document.body.classList.remove("edu-page-enhanced");
      var idxTop = mountGutterTopButton(article, { threshold: 180 });
      var savedIndexPos = consumeReloadPosition();
      if (savedIndexPos && typeof savedIndexPos.windowScrollY === "number") {
        requestAnimationFrame(function () {
          window.scrollTo(0, savedIndexPos.windowScrollY);
          idxTop.sync();
        });
      }
      return;
    }
    var existingStage = article.querySelector(".edu-cards-stage");
    if (existingStage) {
      document.body.classList.add("edu-page-enhanced");
      var existingScroller = existingStage.querySelector(".edu-cards-scroll");
      if (existingScroller && !document.querySelector(".eduoss-top-btn")) {
        mountGutterTopButton(existingStage, { scroller: existingScroller, threshold: 140 });
      }
      return;
    }
    Array.prototype.slice.call(article.querySelectorAll(".edu-tabbed-set, .tabbed-set")).forEach(function (tset) {
      var labels = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-labels > label"));
      var blocks = Array.prototype.slice.call(tset.querySelectorAll(":scope > .tabbed-content > .tabbed-block"));
      if (labels.length >= 2 && labels.length === blocks.length) {
        var frag = document.createDocumentFragment();
        labels.forEach(function (lbl, i) {
          var nh2 = document.createElement("h2");
          nh2.textContent = (lbl.textContent || "").trim();
          frag.appendChild(nh2);
          while (blocks[i].firstChild) frag.appendChild(blocks[i].firstChild);
        });
        tset.replaceWith(frag);
      }
    });
    var h2s = Array.prototype.slice.call(article.children).filter(function (el) { return el.tagName === "H2"; });
    if (h2s.length < 2) {
      document.body.classList.remove("edu-page-enhanced");
      var plainTop = mountGutterTopButton(article, { threshold: 180 });
      var savedPlainPos = consumeReloadPosition();
      if (savedPlainPos && typeof savedPlainPos.windowScrollY === "number") {
        requestAnimationFrame(function () {
          window.scrollTo(0, savedPlainPos.windowScrollY);
          plainTop.sync();
        });
      }
      return;
    }
    // Strip empty wrapper H2 headings (e.g., heading sitting directly above === tab-promoted H2s)
    h2s = h2s.filter(function (h2) {
      var sib = h2.nextSibling;
      while (sib && sib.nodeType === 3 && !sib.nodeValue.trim()) sib = sib.nextSibling;
      if (sib && sib.nodeType === 1 && sib.tagName === "H2") {
        h2.remove();
        return false;
      }
      return true;
    });
    if (h2s.length < 2) {
      document.body.classList.remove("edu-page-enhanced");
      mountGutterTopButton(article, { threshold: 180 });
      return;
    }

    document.body.classList.add("edu-page-enhanced");
    var filterBar = document.createElement("div");
    filterBar.className = "edu-filter-bar";
    var searchInp = document.createElement("input");
    searchInp.type = "search";
    searchInp.className = "edu-field";
    searchInp.style.width = "260px";
    searchInp.placeholder = "Search this page...";
    var chipsWrap = document.createElement("div");
    chipsWrap.className = "edu-filter-chips";
    filterBar.appendChild(searchInp);
    filterBar.appendChild(chipsWrap);

    var stage = document.createElement("div");
    stage.className = "edu-cards-stage";
    var scroller = document.createElement("div");
    scroller.className = "edu-cards-scroll";
    var scrollBtn = document.createElement("button");
    scrollBtn.type = "button";
    scrollBtn.className = "eduoss-scroll-btn";
    scrollBtn.title = "Scroll down";
    scrollBtn.innerHTML = SCROLL_SVG;
    scrollBtn.onclick = function () { scroller.scrollBy({ top: 220, behavior: "smooth" }); };
    stage.appendChild(scroller);
    stage.appendChild(scrollBtn);

    h2s[0].parentNode.insertBefore(filterBar, h2s[0]);
    h2s[0].parentNode.insertBefore(stage, h2s[0]);

    // Modular Page Brief: collapse ONLY explicit leading document-header blockquotes (never standalone callouts)
    var existingHeadRow = article.querySelector(".edu-page-head-row");
    var metaRowTarget = pageMetaRow || (existingHeadRow && existingHeadRow.querySelector(".edu-page-meta-row"));
    if (existingHeadRow && metaRowTarget && !article.querySelector(".edu-leadin-drawer")) {
      var firstLead = existingHeadRow.nextElementSibling;
      if (firstLead && firstLead !== filterBar && firstLead.tagName === "BLOCKQUOTE") {
        var nextSib = firstLead.nextElementSibling;
        if (nextSib && nextSib !== filterBar && nextSib.tagName === "HR") {
          nextSib.remove();
        }
        var drawer = document.createElement("div");
        drawer.className = "edu-leadin-drawer is-collapsed";
        existingHeadRow.parentNode.insertBefore(drawer, firstLead);
        drawer.appendChild(firstLead);
        var briefBtn = document.createElement("button");
        briefBtn.type = "button";
        briefBtn.className = "edu-brief-toggle";
        briefBtn.setAttribute("aria-expanded", "false");
        briefBtn.innerHTML = '<span>Brief</span><svg class="edu-brief-chev" viewBox="0 0 12 12" width="10" height="10" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 4.5L6 8l3.5-3.5"/></svg>';
        briefBtn.onclick = function () {
          var collapsed = drawer.classList.toggle("is-collapsed");
          briefBtn.setAttribute("aria-expanded", collapsed ? "false" : "true");
          if (typeof syncFade === "function") syncFade();
        };
        metaRowTarget.insertBefore(briefBtn, metaRowTarget.firstChild);
      }
    }

    var cards = [];
    for (var idx = 0; idx < h2s.length; idx++) {
      var h2 = h2s[idx];
      var nextH2 = h2s[idx + 1] || null;
      var collected = [];
      var cur = h2.nextSibling;
      while (cur && cur !== nextH2) {
        var nxt = cur.nextSibling;
        collected.push(cur);
        cur = nxt;
      }
      var card = document.createElement("div");
      card.className = "edu-rcard" + (idx > 0 ? " is-collapsed" : "");
      if (h2.id) card.id = h2.id;
      var top = document.createElement("div");
      top.className = "edu-rcard-top";
      var info = document.createElement("div");
      var cTitle = document.createElement("div");
      cTitle.className = "edu-rcard-title";
      cTitle.textContent = (h2.textContent || "").replace(/¶$/, "").trim();
      var secKey = card.id || cTitle.textContent.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "") || "section";
      card.setAttribute("data-section-key", secKey);
      var cardBody = document.createElement("div");
      cardBody.className = "edu-rcard-body";
      collected.forEach(function (n) { cardBody.appendChild(n); });
      h2.remove();

      function clipPreviewWords(raw, maxLen) {
        var clean = String(raw || "").replace(/\s+/g, " ").trim();
        if (!clean) return "";
        if (clean.length <= maxLen) return clean;
        var cut = clean.slice(0, maxLen).replace(/\s+\S*$/, "").replace(/[,;:\-–—]+$/, "");
        return (cut || clean.slice(0, maxLen)) + "…";
      }
      function buildCardPreview(bodyEl) {
        var pEl = bodyEl.querySelector("p");
        if (pEl && (pEl.textContent || "").trim()) {
          var fullBodyLen = (bodyEl.textContent || "").replace(/\s+/g, " ").trim().length;
          var cap = Math.min(108, Math.max(54, Math.floor(fullBodyLen * 0.62)));
          return clipPreviewWords(pEl.textContent, cap);
        }
        var tbl = bodyEl.querySelector("table");
        if (tbl) {
          var rowCount = tbl.querySelectorAll("tbody tr").length;
          var hdrs = Array.prototype.slice.call(tbl.querySelectorAll("thead th")).map(function (th) { return (th.textContent || "").trim(); }).filter(Boolean);
          return clipPreviewWords((rowCount ? rowCount + " rows · " : "Table · ") + hdrs.join(", "), 108);
        }
        var listEl = bodyEl.querySelector("ul, ol");
        if (listEl) {
          var items = listEl.querySelectorAll(":scope > li");
          var firstLi = items.length ? (items[0].textContent || "").replace(/\s+/g, " ").trim() : "";
          return clipPreviewWords(items.length + (items.length === 1 ? " item · " : " items · ") + firstLi, 108);
        }
        if (bodyEl.querySelector("pre.mermaid, .edu-mermaid-wrap")) {
          return "Architecture & flow diagram — expand to view";
        }
        var preEl = bodyEl.querySelector("pre code");
        if (preEl) {
          var codeSnippet = (preEl.textContent || "").replace(/\s+/g, " ").trim();
          var prefix = /\bSELECT\b|\bWITH\b|\bCOPY\b/i.test(codeSnippet) ? "SQL recipe · " : "Command · ";
          return clipPreviewWords(prefix + codeSnippet, 96);
        }
        return clipPreviewWords(bodyEl.textContent || "", 96);
      }

      var cSum = document.createElement("div");
      cSum.className = "edu-rcard-summary";
      cSum.textContent = buildCardPreview(cardBody);
      info.appendChild(cTitle);
      if (cSum.textContent) info.appendChild(cSum);

      var codeEl = cardBody.querySelector("pre:not(.mermaid) code");
      var sqlText = codeEl ? (codeEl.textContent || "").trim() : "";
      var hasSql = Boolean(sqlText) && (mdPath.indexOf("cookbook/") === 0 || /\bSELECT\b/i.test(sqlText));
      var tblMatch = sqlText.match(/\b(?:FROM|JOIN)\s+([a-z0-9_]+\.[a-z0-9_]+)/i);
      var rawText = (cTitle.textContent + " " + cardBody.textContent);
      var explicitSens = cardBody.textContent.match(/\bSensitivity:\s*(L[1-4]_[A-Za-z]+)/i);
      var layerKey = "";
      if (explicitSens) {
        layerKey = explicitSens[1];
      } else if (hasSql) {
        layerKey = /\bL4_Restricted\b/i.test(rawText) ? "L4_Restricted" : (/\bL3_Confidential\b/i.test(rawText) ? "L3_Confidential" : (/\bL2_Internal\b/i.test(rawText) ? "L2_Internal" : "L1_Public"));
      }
      if (layerKey || tblMatch) {
        var metaLine = document.createElement("div");
        metaLine.className = "edu-rcard-meta";
        if (layerKey) {
          var lPill = document.createElement("span");
          lPill.className = "edu-meta-pill " + layerKey.slice(0, 2).toLowerCase();
          lPill.textContent = layerKey;
          metaLine.appendChild(lPill);
        }
        if (tblMatch) {
          var tSpan = document.createElement("span");
          tSpan.textContent = tblMatch[1];
          metaLine.appendChild(tSpan);
        }
        if (hasSql && /snapshot_type\s*=\s*'census'/i.test(sqlText)) {
          var sSpan = document.createElement("span");
          sSpan.textContent = "· Snapshot: census";
          metaLine.appendChild(sSpan);
        }
        info.appendChild(metaLine);
      }

      var cardActs = document.createElement("div");
      cardActs.className = "edu-rcard-actions";
      if (hasSql) {
        var copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "edu-btn";
        copyBtn.textContent = "Copy SQL";
        copyBtn.onclick = (function (txt, btn) {
          return function () {
            if (navigator.clipboard) navigator.clipboard.writeText(txt);
            btn.textContent = "Copied ✓";
            setTimeout(function () { btn.textContent = "Copy SQL"; }, 1200);
          };
        })(sqlText, copyBtn);
        cardActs.appendChild(copyBtn);
      }
      var togBtn = document.createElement("button");
      togBtn.type = "button";
      togBtn.className = "edu-btn edu-btn-quiet";
      togBtn.textContent = idx === 0 ? "Collapse" : "Expand";
      togBtn.onclick = (function (c, b) {
        return function () {
          var collapsed = c.classList.toggle("is-collapsed");
          b.textContent = collapsed ? "Expand" : "Collapse";
          if (!collapsed) renderMermaidDiagrams(c);
          syncFade();
        };
      })(card, togBtn);
      cardActs.appendChild(togBtn);

      top.appendChild(info);
      top.appendChild(cardActs);
      card.appendChild(top);
      card.appendChild(cardBody);
      scroller.appendChild(card);
      var titleLower = cTitle.textContent.toLowerCase();
      cards.push({
        el: card,
        index: idx,
        title: cTitle.textContent,
        titleLower: titleLower,
        isIndex: titleLower.indexOf("quick reference") !== -1,
        text: (titleLower + " " + cardBody.textContent.toLowerCase()),
        btn: togBtn,
        bodyEl: cardBody
      });
    }

    var allChip = document.createElement("button");
    allChip.type = "button";
    allChip.className = "edu-chip active";
    allChip.textContent = "All (" + cards.length + ")";
    chipsWrap.appendChild(allChip);

    var sep = document.createElement("span");
    sep.className = "edu-bar-sep";
    chipsWrap.appendChild(sep);

    var expAllBtn = document.createElement("button");
    expAllBtn.type = "button";
    expAllBtn.className = "edu-chip";
    expAllBtn.textContent = "Expand All";
    var allExpanded = false;
    expAllBtn.onclick = function () {
      allExpanded = !allExpanded;
      expAllBtn.textContent = allExpanded ? "Collapse All" : "Expand All";
      cards.forEach(function (c) {
        if (c.el.style.display === "none") return;
        c.el.classList.toggle("is-collapsed", !allExpanded);
        c.btn.textContent = allExpanded ? "Collapse" : "Expand";
        if (allExpanded) renderMermaidDiagrams(c.el);
      });
      syncFade();
    };
    chipsWrap.appendChild(expAllBtn);

    var searchCtrl = createSectionSearchController({
      inputEl: searchInp,
      countChipEl: allChip,
      scrollerEl: scroller,
      items: cards,
      onExpand: function (el) { renderMermaidDiagrams(el); },
      onUpdate: function () { if (typeof syncFade === "function") syncFade(); }
    });

    var lastJumpedCard = null;
    function collapseCardObj(cObj) {
      if (!cObj) return;
      cObj.el.classList.add("is-collapsed");
      cObj.el.removeAttribute("data-edu-jumped");
      cObj.btn.textContent = "Expand";
    }
    function jumpToAnchorId(slug) {
      var clean = String(slug || "").replace(/^#/, "").trim();
      if (!clean) return false;
      if (searchCtrl.isActive()) searchCtrl.clear();
      var targetEl = Array.prototype.find.call(stage.querySelectorAll("[id]"), function (el) {
        return el.id === clean;
      }) || null;
      if (!targetEl) return false;
      var cardEl = targetEl.classList.contains("edu-rcard") ? targetEl : targetEl.closest(".edu-rcard");
      if (!cardEl) return false;
      var cardObj = cards.find(function (c) { return c.el === cardEl; }) || null;
      if (lastJumpedCard && lastJumpedCard !== cardObj) collapseCardObj(lastJumpedCard);
      cardEl.style.display = "";
      cardEl.classList.remove("is-collapsed");
      cardEl.setAttribute("data-edu-jumped", "1");
      if (cardObj) {
        cardObj.btn.textContent = "Collapse";
        lastJumpedCard = cardObj;
      }
      renderMermaidDiagrams(cardEl);
      syncFade();
      var targetOffset = cardEl.offsetTop - scroller.offsetTop - 8;
      scroller.scrollTo({ top: Math.max(0, targetOffset), behavior: "smooth" });
      cardEl.classList.remove("is-jump-flash");
      void cardEl.offsetWidth;
      cardEl.classList.add("is-jump-flash");
      setTimeout(function () { cardEl.classList.remove("is-jump-flash"); }, 1600);
      return true;
    }

    var topCtrl = mountGutterTopButton(stage, {
      scroller: scroller,
      threshold: 140,
      onClick: function () {
        if (lastJumpedCard) {
          collapseCardObj(lastJumpedCard);
          lastJumpedCard = null;
        }
        scroller.scrollTo({ top: 0, behavior: "smooth" });
        syncFade();
      }
    });

    stage.addEventListener("click", function (ev) {
      var anchor = ev.target && ev.target.closest ? ev.target.closest("a[href]") : null;
      if (!anchor) return;
      var samePage = false;
      var hashStr = "";
      try {
        var u = new URL(anchor.href, window.location.href);
        samePage = u.origin === window.location.origin && u.pathname.replace(/\/$/, "") === window.location.pathname.replace(/\/$/, "");
        hashStr = u.hash || "";
      } catch (_e) {
        var rawHref = anchor.getAttribute("href") || "";
        if (rawHref.indexOf("#") === 0) {
          samePage = true;
          hashStr = rawHref;
        }
      }
      if (samePage && hashStr.length > 1 && jumpToAnchorId(hashStr.slice(1))) {
        ev.preventDefault();
        ev.stopPropagation();
      }
    }, true);

    function syncFade() {
      var topY = stage.getBoundingClientRect().top;
      if (topY > 0 && window.innerHeight > topY + 220) {
        scroller.style.maxHeight = Math.floor(window.innerHeight - topY - 18) + "px";
      }
      var hasOverflow = scroller.scrollHeight > scroller.clientHeight + 6;
      var atTop = scroller.scrollTop > 6;
      var atBot = hasOverflow && (scroller.scrollTop + scroller.clientHeight < scroller.scrollHeight - 6);
      stage.setAttribute("data-scroll-top", atTop ? "1" : "0");
      stage.setAttribute("data-scroll-bottom", atBot ? "1" : "0");
      topCtrl.sync();
    }
    scroller.addEventListener("scroll", syncFade, { passive: true });
    window.addEventListener("resize", syncFade, { passive: true });
    window.addEventListener("hashchange", function () {
      if (window.location.hash) jumpToAnchorId(window.location.hash);
    });
    setTimeout(function () {
      var savedPos = consumeReloadPosition();
      if (savedPos) {
        if (savedPos.searchQuery) {
          searchInp.value = savedPos.searchQuery;
          searchCtrl.apply(savedPos.searchQuery);
        }
        if (savedPos.hasCards && Array.isArray(savedPos.openKeys)) {
          var openSet = new Set(savedPos.openKeys);
          cards.forEach(function (c) {
            var key = c.el.id ? ("id:" + c.el.id) : ("title:" + c.title);
            var shouldOpen = openSet.has(key);
            c.el.classList.toggle("is-collapsed", !shouldOpen);
            c.btn.textContent = shouldOpen ? "Collapse" : "Expand";
            if (savedPos.jumpedKey && key === savedPos.jumpedKey && shouldOpen) {
              c.el.setAttribute("data-edu-jumped", "1");
              lastJumpedCard = c;
            }
          });
        }
        syncFade();
        requestAnimationFrame(function () {
          if (typeof savedPos.scrollerScrollTop === "number") scroller.scrollTop = savedPos.scrollerScrollTop;
          if (typeof savedPos.windowScrollY === "number") window.scrollTo(0, savedPos.windowScrollY);
          syncFade();
        });
      } else {
        syncFade();
        if (window.location.hash) jumpToAnchorId(window.location.hash);
      }
    }, 80);
  }

  var mermaidInitialized = false;
  function renderMermaidDiagrams(scope) {
    if (typeof window.mermaid === "undefined" || !window.mermaid.run) return;
    if (!mermaidInitialized) {
      try {
        window.mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: "base",
          themeVariables: {
            fontFamily: "Inter, -apple-system, BlinkMacSystemFont, sans-serif",
            fontSize: "13px",
            primaryColor: "#eff6ff",
            primaryTextColor: "#111827",
            primaryBorderColor: "#bfdbfe",
            lineColor: "#64748b",
            secondaryColor: "#f8fafc",
            tertiaryColor: "#ffffff",
            edgeLabelBackground: "#ffffff"
          }
        });
        mermaidInitialized = true;
      } catch (_e) {
        return;
      }
    }
    var root = scope || document;
    var nodes = [];
    Array.prototype.forEach.call(root.querySelectorAll("pre.mermaid"), function (pre) {
      if (pre.dataset.eduMermaidDone) return;
      var card = pre.closest(".edu-rcard");
      if (card && card.classList.contains("is-collapsed")) return;
      var code = pre.querySelector("code");
      var src = (code ? code.textContent : pre.textContent || "").trim();
      if (!src) return;
      pre.dataset.eduMermaidDone = "1";
      var box = document.createElement("div");
      box.className = "edu-mermaid-wrap mermaid";
      box.textContent = src;
      pre.replaceWith(box);
      nodes.push(box);
    });
    if (nodes.length) {
      try {
        window.mermaid.run({ nodes: nodes });
      } catch (_e) {}
    }
  }

  function wireEditButtons() {
    var mdPath = resolveCurrentMarkdownPath();
    var editLinks = document.querySelectorAll('a.md-content__button[title*="Edit"]');
    editLinks.forEach(function (el) {
      el.style.display = "none";
      if (!canEdit || !mdPath || el.dataset.eduWired) return;
      el.dataset.eduWired = "1";
      el.addEventListener("click", function (ev) {
        ev.preventDefault();
        openEditor(mdPath, false);
      });
    });
    injectTopTabPlus();
    injectRailPagePlus();
    upgradePageCardsAndHeader(mdPath);
    renderMermaidDiagrams(document);
  }

  var SESSION_CACHE_KEY = "eduoss_cookbook_session_v1";
  var sessionFetchedOnce = false;
  try {
    var cachedSessRaw = window.sessionStorage.getItem(SESSION_CACHE_KEY);
    if (cachedSessRaw) {
      var cachedSess = JSON.parse(cachedSessRaw);
      if (cachedSess && typeof cachedSess.can_edit === "boolean") {
        canEdit = cachedSess.can_edit;
        if (typeof cachedSess.tab_count === "number") tabSummary = cachedSess;
      }
    }
  } catch (_e) {}

  function refreshSession() {
    // Enhance DOM synchronously before Frame 1 using cached session state (zero white flash / zero sidebar jump)
    wireEditButtons();
    if (sessionFetchedOnce) return;
    sessionFetchedOnce = true;
    fetch("/cookbook-api/session", { credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : { can_edit: false }; })
      .then(function (s) {
        var nextCanEdit = Boolean(s && s.can_edit);
        var prevCanEdit = canEdit;
        var prevTabsJson = JSON.stringify(tabSummary || {});
        canEdit = nextCanEdit;
        if (s && typeof s.tab_count === "number") tabSummary = s;
        try {
          window.sessionStorage.setItem(SESSION_CACHE_KEY, JSON.stringify({ can_edit: canEdit, ...(tabSummary || {}) }));
        } catch (_e) {}
        if (nextCanEdit !== prevCanEdit || JSON.stringify(tabSummary || {}) !== prevTabsJson) {
          wireEditButtons();
        }
      })
      .catch(function () {});
  }

  if (typeof document$ !== "undefined" && document$.subscribe) {
    document$.subscribe(refreshSession);
  } else {
    document.addEventListener("DOMContentLoaded", refreshSession);
  }
