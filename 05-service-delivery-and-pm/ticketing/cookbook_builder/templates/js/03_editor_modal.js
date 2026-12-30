  function releasePageLock(mdPath, useBeacon) {
    if (!mdPath) return;
    var payload = JSON.stringify({ path: mdPath });
    if (useBeacon && navigator.sendBeacon) {
      try {
        navigator.sendBeacon("/cookbook-api/unlock", new Blob([payload], { type: "application/json" }));
        return;
      } catch (_e) {}
    }
    fetch("/cookbook-api/unlock", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: payload,
      keepalive: true
    }).catch(function () {});
  }

  function openEditor(mdPath, openWithNewSection) {
    fetch("/cookbook-api/lock", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: mdPath })
    })
      .then(function (lr) {
        return lr.json().catch(function () { return {}; }).then(function (lj) {
          if (lr.status === 423) {
            throw new Error("Locked by " + (lj.holder || "another editor") + ". Waiting for lock release...");
          }
          if (!lr.ok) throw new Error(lj.error || ("Unable to lock page (" + lr.status + ")"));
          return fetch("/cookbook-api/page?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" });
        });
      })
      .then(function (r) {
        if (!r.ok) throw new Error("Unable to load page (" + r.status + ")");
        return r.json();
      })
      .then(function (data) {
        var raw = data.content || "";
        var prefix = "";
        var bodyText = raw;
        var mastInfo = extractBalancedMasthead(raw);
        prefix = mastInfo.prefix;
        bodyText = mastInfo.bodyText;

        var backdrop = document.createElement("div");
        backdrop.className = "edu-edit-modal-backdrop";
        var modal = document.createElement("div");
        modal.className = "edu-edit-modal";
        modal.setAttribute("role", "dialog");
        modal.setAttribute("aria-modal", "true");
        modal.setAttribute("aria-label", "Cookbook Editor for " + mdPath);

        var isDirty = false;
        var baseRev = data.revision != null ? String(data.revision) : "";
        var lockNotice = document.createElement("div");
        lockNotice.style.cssText = "display:none;align-items:center;justify-content:space-between;gap:10px;padding:7px 14px;font-size:0.75rem;background:#fef3c7;color:#92400e;border-bottom:1px solid #fde68a;";
        function showLockNotice(msg, showConflictActions) {
          lockNotice.textContent = "";
          var span = document.createElement("span");
          span.textContent = msg;
          lockNotice.appendChild(span);
          if (showConflictActions) {
            var actWrap = document.createElement("div");
            actWrap.style.cssText = "display:flex;gap:6px;flex-shrink:0;";
            if (isDirty) {
              var cBtn = document.createElement("button");
              cBtn.type = "button";
              cBtn.className = "edu-btn";
              cBtn.textContent = "Copy mine & refresh";
              cBtn.onclick = function () {
                if (navigator.clipboard && ta) navigator.clipboard.writeText(ta.value).catch(function () {});
                isDirty = false;
                cleanupModal();
                openEditor(mdPath, false);
              };
              actWrap.appendChild(cBtn);
            }
            var rBtn = document.createElement("button");
            rBtn.type = "button";
            rBtn.className = "edu-btn";
            rBtn.textContent = "Refresh";
            rBtn.onclick = function () {
              isDirty = false;
              cleanupModal();
              openEditor(mdPath, false);
            };
            actWrap.appendChild(rBtn);
            lockNotice.appendChild(actWrap);
          }
          lockNotice.style.display = "flex";
        }
        function hideLockNotice() { lockNotice.style.display = "none"; }
        var lockCtrl = window.EduOssEditLock ? window.EduOssEditLock.create({
          idleMs: 60000,
          heartbeatMs: 20000,
          postSaveGraceMs: 0,
          baseRevision: baseRev,
          isDirty: function () { return isDirty; },
          acquire: function () {
            return fetch("/cookbook-api/lock", {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: mdPath })
            }).then(function (r) {
              return r.json().catch(function () { return {}; }).then(function (j) {
                return { acquired: r.ok, holder: j.holder || "", expiresInS: j.expires_in_s || 0, revision: j.revision };
              });
            });
          },
          release: function (useBeacon) { releasePageLock(mdPath, useBeacon); },
          checkRevision: function () {
            return fetch("/cookbook-api/lock?path=" + encodeURIComponent(mdPath), { credentials: "same-origin" })
              .then(function (r) { return r.ok ? r.json() : {}; })
              .then(function (j) { return j.revision != null ? String(j.revision) : null; });
          },
          onStateChange: function (ev) {
            if (ev.state === "held") {
              hideLockNotice();
            } else if (ev.state === "stale_clean") {
              isDirty = false;
              cleanupModal();
              openEditor(mdPath, false);
            } else if (ev.state === "idle_released") {
              showLockNotice("Paused after inactivity. Keep editing to continue.", false);
            } else if (ev.state === "overwritten") {
              saveBtn.disabled = true;
              showLockNotice("Saved by someone else while you stepped away.", true);
            } else if (ev.state === "locked_by_other") {
              saveBtn.disabled = true;
              showLockNotice("Being edited by " + (ev.holder || "a teammate") + ".", true);
            }
          }
        }) : null;
        if (lockCtrl) lockCtrl.touch();
        function beforeUnloadGuard(ev) {
          if (!isDirty) return;
          ev.preventDefault();
          ev.returnValue = "";
        }
        window.addEventListener("beforeunload", beforeUnloadGuard);
        function cleanupModal() {
          if (lockCtrl) lockCtrl.destroy(); else releasePageLock(mdPath, false);
          window.removeEventListener("beforeunload", beforeUnloadGuard);
          document.removeEventListener("selectionchange", updateActiveTools);
          document.removeEventListener("keydown", onModalKeydown);
          backdrop.remove();
        }
        function tryClose() {
          if (isDirty && !window.confirm("Discard unsaved Cookbook edits?")) return;
          cleanupModal();
        }
        backdrop.addEventListener("click", function (ev) {
          if (ev.target === backdrop) tryClose();
        });

        var header = document.createElement("div");
        header.className = "edu-edit-header";
        var titleWrap = document.createElement("div");
        titleWrap.className = "edu-edit-title-wrap";
        var h1Text = ((document.querySelector(".md-typeset h1") || {}).textContent || mdPath).replace(/¶$/, "").trim();
        var titleMain = document.createElement("span");
        titleMain.className = "edu-edit-title-main";
        titleMain.textContent = h1Text;
        var titlePath = document.createElement("span");
        titlePath.className = "edu-edit-title-path";
        titlePath.textContent = mdPath;
        titleWrap.appendChild(titleMain);
        titleWrap.appendChild(titlePath);

        var rightGroup = document.createElement("div");
        rightGroup.style.display = "flex";
        rightGroup.style.gap = "8px";
        rightGroup.style.alignItems = "center";

        var body = document.createElement("div");
        body.className = "edu-edit-body mode-visual";
        var currentMode = "visual";

        var segWrap = document.createElement("div");
        segWrap.className = "edu-edit-segmented";
        segWrap.setAttribute("role", "tablist");
        var modeBtns = [];
        [["visual", "Visual"], ["split", "Split"], ["markdown", "Markdown"]].forEach(function (pair) {
          var b = document.createElement("button");
          b.className = "edu-seg-btn" + (pair[0] === "visual" ? " active" : "");
          b.type = "button";
          b.textContent = pair[1];
          b.onclick = function () {
            currentMode = pair[0];
            modeBtns.forEach(function (x) { x.classList.remove("active"); });
            b.classList.add("active");
            body.className = "edu-edit-body mode-" + pair[0];
            updateActiveTools();
          };
          modeBtns.push(b);
          segWrap.appendChild(b);
        });
        rightGroup.appendChild(segWrap);

        if (data.is_generated) {
          var resetBtn = document.createElement("button");
          resetBtn.className = "edu-btn edu-btn-quiet";
          resetBtn.type = "button";
          resetBtn.textContent = "Reset";
          resetBtn.title = "Restore generated Markdown from dbt / glossary YAML";
          resetBtn.onclick = function () {
            if (!window.confirm("Reset this page back to the dbt/YAML generated source?")) return;
            fetch("/cookbook-api/reset", {
              method: "POST",
              credentials: "same-origin",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ path: mdPath })
            })
              .then(function (r) { return r.json(); })
              .then(function (res) {
                if (res && typeof res.content === "string") {
                  ta.value = res.content;
                  preview.innerHTML = renderMarkdownPreview(ta.value);
                  rebuildSectionRail();
                  isDirty = false;
                  saveBtn.disabled = true;
                }
              });
          };
          rightGroup.appendChild(resetBtn);
        }

        var discardBtn = document.createElement("button");
        discardBtn.className = "edu-btn";
        discardBtn.type = "button";
        discardBtn.textContent = "Discard";
        discardBtn.onclick = tryClose;
        rightGroup.appendChild(discardBtn);

        var saveBtn = document.createElement("button");
        saveBtn.className = "edu-btn edu-btn-primary";
        saveBtn.type = "button";
        saveBtn.textContent = "Publish";
        saveBtn.disabled = true;
        rightGroup.appendChild(saveBtn);

        header.appendChild(titleWrap);
        header.appendChild(rightGroup);

        var sheetBody = document.createElement("div");
        sheetBody.className = "edu-edit-sheet-body";

        var rail = document.createElement("aside");
        rail.className = "edu-edit-rail";
        var railTop = document.createElement("div");
        railTop.className = "edu-rail-top";
        var railAddBtn = document.createElement("button");
        railAddBtn.className = "edu-circle-icon";
        railAddBtn.type = "button";
        railAddBtn.title = "New section or SQL recipe";
        railAddBtn.setAttribute("aria-label", "New section or SQL recipe");
        railAddBtn.innerHTML = PLUS_SVG;
        railTop.appendChild(railAddBtn);
        var railList = document.createElement("div");
        rail.appendChild(railTop);
        rail.appendChild(railList);

        var mainPane = document.createElement("div");
        mainPane.className = "edu-edit-main";

        var inlineForm = document.createElement("div");
        inlineForm.className = "edu-edit-inline-form";

        var ta = document.createElement("textarea");
        ta.className = "edu-edit-textarea";
        ta.spellcheck = false;
        ta.value = bodyText;

        var preview = document.createElement("div");
        preview.className = "edu-edit-preview";
        preview.contentEditable = "true";
        preview.spellcheck = true;
        preview.innerHTML = renderMarkdownPreview(bodyText);

        function rebuildSectionRail() {
          railList.innerHTML = "";
          var headings = preview.querySelectorAll("h2");
          headings.forEach(function (h2, idx) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "edu-edit-rail-link" + (idx === 0 ? " active" : "");
            btn.textContent = (h2.textContent || "").trim() || ("Section " + (idx + 1));
            btn.onclick = function () {
              railList.querySelectorAll(".edu-edit-rail-link").forEach(function (x) { x.classList.remove("active"); });
              btn.classList.add("active");
              h2.scrollIntoView({ behavior: "smooth", block: "start" });
            };
            railList.appendChild(btn);
          });
        }
        rebuildSectionRail();

        function insertNewSectionBlock() {
          var isSql = mdPath.indexOf("cookbook/") === 0;
          var htmlSnippet = isSql
            ? '<h2>New SQL Recipe</h2>' + buildCodeBlockHtml("sql", "SELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;")
            : '<h2>New Governance or Runbook Section</h2><p>Document the canonical rule, steward, or operational step here.</p>';
          if (currentMode === "markdown") {
            var mdSnippet = isSql
              ? "\n\n## New SQL Recipe\n\n```sql\nSELECT term_code, student_campus_code\nFROM main_semantic.sem_enrollment_kpis\nWHERE term_code = '20253' AND snapshot_type = 'census' AND snapshot_version = 1;\n```\n"
              : "\n\n## New Governance or Runbook Section\n\nDocument the canonical rule, steward, or operational step here.\n";
            ta.value = ta.value.replace(/\s*$/, "") + mdSnippet;
            ta.dispatchEvent(new Event("input"));
          } else {
            var tmp = document.createElement("div");
            tmp.innerHTML = htmlSnippet;
            var firstInserted = tmp.firstElementChild;
            while (tmp.firstChild) preview.appendChild(tmp.firstChild);
            preview.dispatchEvent(new Event("input"));
            rebuildSectionRail();
            if (firstInserted) firstInserted.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        }
        railAddBtn.onclick = insertNewSectionBlock;

        preview.addEventListener("input", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-input")) {
            var tabBlk = tgt.closest(".edu-edit-tab-block");
            if (tabBlk) tabBlk.setAttribute("data-tab-title", tgt.value || "Recipe");
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var sel = callBlk.querySelector(".edu-edit-block-select");
              callBlk.setAttribute("data-admonition-head", (sel ? sel.value : "info") + ' "' + (tgt.value || "") + '"');
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dsel = detBlk.querySelector(".edu-edit-block-select");
              detBlk.setAttribute("data-details-head", (dsel ? dsel.value : "note") + ' "' + (tgt.value || "") + '"');
            }
          }
        });
        preview.addEventListener("change", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-select")) {
            var callBlk = tgt.closest(".edu-edit-callout");
            if (callBlk) {
              var inp = callBlk.querySelector(".edu-edit-block-input");
              callBlk.setAttribute("data-admonition-head", tgt.value + ' "' + (inp ? inp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
            var detBlk = tgt.closest(".edu-edit-details-block");
            if (detBlk) {
              var dinp = detBlk.querySelector(".edu-edit-block-input");
              detBlk.setAttribute("data-details-head", tgt.value + ' "' + (dinp ? dinp.value : "") + '"');
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.classList && tgt.classList.contains("edu-edit-lang-pill")) {
            var wrap = tgt.closest(".edu-edit-code-wrap");
            if (wrap) {
              wrap.setAttribute("data-lang", tgt.value);
              var pre = wrap.querySelector("pre");
              if (pre) pre.setAttribute("data-lang", tgt.value);
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.type === "checkbox") {
            preview.dispatchEvent(new Event("input"));
          }
        });
        preview.addEventListener("click", function (ev) {
          var tgt = ev.target;
          if (tgt && tgt.classList && tgt.classList.contains("edu-edit-block-remove")) {
            var blk = tgt.closest(".edu-edit-callout, .edu-edit-details-block, .edu-edit-tab-block, .edu-edit-brief-block");
            if (blk) {
              blk.remove();
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.classList && tgt.classList.contains("edu-edit-card-add")) {
            var grid = tgt.closest(".edu-edit-card-grid");
            var wrap = grid && grid.querySelector(".edu-edit-card-grid-items");
            if (wrap) {
              var tmp = document.createElement("div");
              tmp.innerHTML = buildSingleCardItemHtml({ icon: ":lucide-file-text:{ .lg .middle }", title: "New Practice Area", body: "Describe this area.", links: "" });
              wrap.appendChild(tmp.firstElementChild);
              preview.dispatchEvent(new Event("input"));
            }
          } else if (tgt && tgt.classList && tgt.classList.contains("edu-edit-card-remove")) {
            var cardEl = tgt.closest(".edu-edit-grid-card-item");
            if (cardEl) {
              cardEl.remove();
              preview.dispatchEvent(new Event("input"));
            }
          }
        });

        function markDirty() {
          if (lockCtrl) lockCtrl.touch();
          if (!isDirty) {
            isDirty = true;
            saveBtn.disabled = false;
            saveBtn.textContent = "Publish ●";
          }
        }

        var syncing = false;
        ta.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          preview.innerHTML = renderMarkdownPreview(ta.value);
          rebuildSectionRail();
          syncing = false;
        });
        preview.addEventListener("input", function () {
          markDirty();
          if (syncing) return;
          syncing = true;
          ta.value = htmlToMarkdown(preview);
          rebuildSectionRail();
          syncing = false;
        });

        var savedRange = null;
        function saveSelection() {
          var sel = window.getSelection();
          if (sel && sel.rangeCount > 0 && preview.contains(sel.anchorNode)) {
            savedRange = sel.getRangeAt(0).cloneRange();
          }
        }

        var svgUndo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 15 3 9m0 0 6-6M3 9h12a6 6 0 0 1 0 12h-3"/></svg>';
        var svgRedo = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="m15 15 6-6m0 0-6-6m6 6H9a6 6 0 0 0 0 12h3"/></svg>';
        var svgBold = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12h9a4 4 0 0 1 0 8H7a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h7a4 4 0 0 1 0 8"/></svg>';
        var svgItalic = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><line x1="19" y1="4" x2="10" y2="4"/><line x1="14" y1="20" x2="5" y2="20"/><line x1="15" y1="4" x2="9" y2="20"/></svg>';
        var svgCode = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        var svgLink = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
        var svgUl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M9 6h11M9 12h11M9 18h11"/><circle cx="4.5" cy="6" r="1" fill="currentColor"/><circle cx="4.5" cy="12" r="1" fill="currentColor"/><circle cx="4.5" cy="18" r="1" fill="currentColor"/></svg>';
        var svgOl = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M10 6h10M10 12h10M10 18h10"/><path d="M4 6h1v4M4 10h2M4 15.5a1.5 1.5 0 0 1 3 0c0 1-3 2-3 3h3" stroke-width="1.6"/></svg>';
        var svgCheck = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3.5" y="4.5" width="6" height="6" rx="1.2"/><path d="m5 7.5 1.2 1.2 2-2.2M13 7.5h7.5M3.5 14.5h6v6h-6zM13 17.5h7.5"/></svg>';
        var svgTable = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="M3 9.5h18M9.5 9.5V20M15 9.5V20"/></svg>';
        var svgSql = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><path d="m8 10 3 2.5L8 15M13 15h3"/></svg>';
        var svgCallout = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M12 11.5v5M12 8h.01"/></svg>';
        var svgDetails = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2.5"/><path d="m8 10 4 4 4-4"/></svg>';
        var svgMermaid = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3.5" width="7" height="5" rx="1.2"/><rect x="14" y="3.5" width="7" height="5" rx="1.2"/><rect x="8.5" y="15.5" width="7" height="5" rx="1.2"/><path d="M6.5 8.5v3h11v-3M12 11.5v4"/></svg>';
        var svgMath = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M18 5H7l6 7-6 7h11"/></svg>';
        var svgQuote = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6v12M9 8h11M9 12h11M9 16h7"/></svg>';
        var svgHr = '<svg class="edu-tool-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round"><path d="M4 12h16"/></svg>';

        function openLinkForm() {
          saveSelection();
          inlineForm.innerHTML = "";
          inlineForm.dataset.kind = "link";
          inlineForm.className = "edu-edit-inline-form open";
          var dlId = "edu-cookbook-pages-dl";
          var dl = document.getElementById(dlId);
          if (!dl) {
            dl = document.createElement("datalist");
            dl.id = dlId;
            Array.from(editablePages).sort().forEach(function (pg) {
              var opt = document.createElement("option");
              opt.value = "/cookbook/" + (pg === "index.md" ? "" : pg.replace(/\.md$/, "/"));
              dl.appendChild(opt);
            });
            modal.appendChild(dl);
          }
          var urlInp = document.createElement("input");
          urlInp.className = "edu-edit-inline-input";
          urlInp.setAttribute("list", dlId);
          urlInp.placeholder = "Pick a Cookbook page or paste URL...";
          urlInp.value = "/cookbook/";
          urlInp.style.minWidth = "300px";
          var applyLink = document.createElement("button");
          applyLink.className = "edu-btn edu-btn-primary";
          applyLink.type = "button";
          applyLink.textContent = "Insert Link";
          var cancelLink = document.createElement("button");
          cancelLink.className = "edu-edit-icon-close";
          cancelLink.type = "button";
          cancelLink.innerHTML = "&times;";
          cancelLink.setAttribute("aria-label", "Dismiss link bar");
          cancelLink.onclick = function () { inlineForm.className = "edu-edit-inline-form"; };
          function submitLink() {
            var u = urlInp.value.trim();
            if (!u) return;
            inlineForm.className = "edu-edit-inline-form";
            if (currentMode === "markdown") {
              wrapOrInsert(ta, "[", "](" + u + ")", "Link text");
            } else {
              preview.focus();
              if (savedRange) {
                var s = window.getSelection();
                s.removeAllRanges();
                s.addRange(savedRange);
              }
              document.execCommand("createLink", false, u);
              preview.dispatchEvent(new Event("input"));
            }
          }
          applyLink.onclick = submitLink;
          urlInp.addEventListener("keydown", function (ev) {
            if (ev.key === "Enter") { ev.preventDefault(); submitLink(); }
          });
          inlineForm.appendChild(urlInp);
          inlineForm.appendChild(applyLink);
          inlineForm.appendChild(cancelLink);
          urlInp.focus();
          urlInp.select();
        }

        var toolbar = document.createElement("div");
        toolbar.className = "edu-edit-toolbar";
        var toolsRow = document.createElement("div");
        toolsRow.className = "edu-edit-tools-row";

        var tools = [
          [svgUndo, "", "", "", function () { document.execCommand("undo"); }, null, "Undo (Cmd/Ctrl+Z)"],
          [svgRedo, "", "", "", function () { document.execCommand("redo"); }, null, "Redo (Cmd/Ctrl+Shift+Z)"],
          "sep",
          ["<span class='edu-tool-h2'>H2</span>", "## ", "", "Section Heading", function () { document.execCommand("formatBlock", false, "h2"); }, "h2", "Section Heading (H2)"],
          ["<span class='edu-tool-h3'>H3</span>", "### ", "", "Subsection Heading", function () { document.execCommand("formatBlock", false, "h3"); }, "h3", "Subsection Heading (H3)"],
          "sep",
          [svgBold, "**", "**", "bold text", function () { document.execCommand("bold"); }, "bold", "Bold (Cmd/Ctrl+B)"],
          [svgItalic, "*", "*", "italic text", function () { document.execCommand("italic"); }, "italic", "Italic (Cmd/Ctrl+I)"],
          [svgCode, "`", "`", "column_name", function () { document.execCommand("insertHTML", false, '<code spellcheck="false">' + escHtml(window.getSelection().toString() || "column_name") + "</code>"); }, "code", "Inline Code (Cmd/Ctrl+E)"],
          [svgLink, "[", "](/cookbook/)", "Link text", openLinkForm, "link", "Insert Link (Cmd/Ctrl+K)"],
          "sep",
          [svgUl, "- ", "", "List item", function () { document.execCommand("insertUnorderedList"); }, "list", "Bulleted List"],
          [svgOl, "1. ", "", "Step", function () { document.execCommand("insertOrderedList"); }, "ol", "Numbered List"],
          [svgCheck, "- [ ] ", "", "Checklist item", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Checklist item</li></ul><p></p>'); }, "task", "Checklist (- [ ])"],
          "sep",
          [svgTable, "\n| Column | Rule |\n| :--- | :--- |\n| ", " | Description |\n", "term_code", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }, null, "Table"],
          [svgSql, "\n```sql\n", "\n```\n", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT * FROM main_semantic.sem_enrollment_kpis LIMIT 10;") + "<p></p>"); }, null, "Code Block"],
          [svgCallout, '\n!!! info "Note"\n    ', "\n", "Add guidance for analysts here.", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Add guidance for analysts here.</p>") + "<p></p>"); }, null, "Callout (!!!)"],
          [svgDetails, '\n??? note "Details"\n    ', "\n", "Expandable details here.", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Expandable details here.</p>") + "<p></p>"); }, null, "Collapsible Detail (???)"],
          [svgMermaid, "\n```mermaid\n", "\n```\n", "flowchart LR\n  A[Source] --> B[Gold]", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A[Source] --> B[Gold]") + "<p></p>"); }, null, "Mermaid Diagram"],
          [svgMath, "\n$$\n", "\n$$\n", "z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">z = 0.6745 \\cdot \\frac{x - \\tilde{x}}{\\mathrm{MAD}}</div><p></p>'); }, null, "Math Block ($$)"],
          [svgQuote, "> ", "", "Quotation or governing note", function () { document.execCommand("formatBlock", false, "blockquote"); }, null, "Blockquote"],
          [svgHr, "\n---\n", "", "", function () { document.execCommand("insertHTML", false, "<hr /><p></p>"); }, null, "Divider (---)"]
        ];
        var toolBtnMap = {};
        tools.forEach(function (t) {
          if (t === "sep") {
            var sep = document.createElement("span");
            sep.className = "edu-tool-sep";
            toolsRow.appendChild(sep);
            return;
          }
          var btn = document.createElement("button");
          btn.className = "edu-tool-btn";
          btn.type = "button";
          btn.innerHTML = t[0];
          if (t[6]) {
            btn.title = t[6];
            btn.setAttribute("aria-label", t[6]);
          }
          if (t[5]) toolBtnMap[t[5]] = btn;
          btn.onclick = function () {
            if (t[5] === "link") {
              t[4]();
              return;
            }
            if (currentMode === "markdown") {
              wrapOrInsert(ta, t[1], t[2], t[3]);
            } else {
              preview.focus();
              t[4]();
              preview.dispatchEvent(new Event("input"));
            }
          };
          toolsRow.appendChild(btn);
        });

        var tableTools = document.createElement("div");
        tableTools.className = "edu-edit-table-tools";
        var activeTable = null;
        var activeRow = null;
        var activeCell = null;
        var ROW_ICON_SVG =
          '<svg class="edu-stepper-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">' +
          '<rect x="2" y="2.2" width="12" height="11.6" rx="1.6"/>' +
          '<rect x="2.6" y="6.2" width="10.8" height="3.6" fill="currentColor" fill-opacity="0.22" stroke="none"/>' +
          '<line x1="2" y1="6.1" x2="14" y2="6.1"/><line x1="2" y1="9.9" x2="14" y2="9.9"/>' +
          "</svg>";
        var COL_ICON_SVG =
          '<svg class="edu-stepper-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" aria-hidden="true">' +
          '<rect x="2" y="2.2" width="12" height="11.6" rx="1.6"/>' +
          '<rect x="6.2" y="2.8" width="3.6" height="10.4" fill="currentColor" fill-opacity="0.22" stroke="none"/>' +
          '<line x1="6.1" y1="2.2" x2="6.1" y2="13.8"/><line x1="9.9" y1="2.2" x2="9.9" y2="13.8"/>' +
          "</svg>";

        function focusTableCell(cell) {
          if (!cell) return;
          try {
            var r = document.createRange();
            r.selectNodeContents(cell);
            r.collapse(true);
            var s = window.getSelection();
            if (s) {
              s.removeAllRanges();
              s.addRange(r);
            }
          } catch (_e) {}
        }

        function buildTableStepper(label, iconSvg, onMinus, minusAction, onPlus, plusAction) {
          var grp = document.createElement("div");
          grp.className = "edu-table-stepper";
          grp.setAttribute("role", "group");
          grp.setAttribute("aria-label", label);

          var minBtn = document.createElement("button");
          minBtn.type = "button";
          minBtn.className = "edu-stepper-btn";
          minBtn.dataset.tableAction = minusAction;
          minBtn.textContent = "−";
          minBtn.title = "Remove " + label.toLowerCase();
          minBtn.setAttribute("aria-label", "Remove " + label.toLowerCase());
          minBtn.onmousedown = function (ev) { ev.preventDefault(); };
          minBtn.onclick = onMinus;

          var ico = document.createElement("span");
          ico.className = "edu-stepper-glyph";
          ico.title = label;
          ico.innerHTML = iconSvg;

          var plsBtn = document.createElement("button");
          plsBtn.type = "button";
          plsBtn.className = "edu-stepper-btn";
          plsBtn.dataset.tableAction = plusAction;
          plsBtn.textContent = "+";
          plsBtn.title = "Add " + label.toLowerCase();
          plsBtn.setAttribute("aria-label", "Add " + label.toLowerCase());
          plsBtn.onmousedown = function (ev) { ev.preventDefault(); };
          plsBtn.onclick = onPlus;

          grp.appendChild(minBtn);
          grp.appendChild(ico);
          grp.appendChild(plsBtn);
          return grp;
        }

        tableTools.appendChild(buildTableStepper(
          "Row",
          ROW_ICON_SVG,
          function () {
            if (!activeTable) return;
            var tbody = activeTable.querySelector("tbody") || activeTable;
            var bodyRows = Array.prototype.slice.call(tbody.querySelectorAll("tr"));
            if (bodyRows.length <= 1) return;
            var targetRow = activeRow && activeRow.parentNode === tbody ? activeRow : bodyRows[bodyRows.length - 1];
            if (!targetRow) return;
            var colIdx = activeCell ? activeCell.cellIndex : 0;
            var nextRow = targetRow.nextElementSibling || targetRow.previousElementSibling;
            targetRow.remove();
            if (nextRow && nextRow.cells && nextRow.cells.length) {
              focusTableCell(nextRow.cells[Math.min(colIdx, nextRow.cells.length - 1)]);
            }
            preview.dispatchEvent(new Event("input"));
            updateActiveTools();
          },
          "row-del",
          function () {
            if (!activeTable) return;
            var tbody = activeTable.querySelector("tbody") || activeTable;
            var cols = (activeTable.querySelector("tr") || { cells: [] }).cells.length || 2;
            var tr = document.createElement("tr");
            for (var c = 0; c < cols; c++) {
              var td = document.createElement("td");
              td.textContent = "Value";
              tr.appendChild(td);
            }
            if (activeRow && activeRow.parentNode === tbody) {
              tbody.insertBefore(tr, activeRow.nextSibling);
            } else {
              tbody.insertBefore(tr, tbody.firstChild);
            }
            focusTableCell(tr.cells[activeCell ? Math.min(activeCell.cellIndex, tr.cells.length - 1) : 0]);
            preview.dispatchEvent(new Event("input"));
            updateActiveTools();
          },
          "row-add"
        ));

        tableTools.appendChild(buildTableStepper(
          "Column",
          COL_ICON_SVG,
          function () {
            if (!activeTable) return;
            var curCols = activeTable.querySelector("tr") ? activeTable.querySelector("tr").children.length : 0;
            if (curCols <= 1) return;
            var colIdx = activeCell && activeCell.cellIndex >= 0 ? activeCell.cellIndex : curCols - 1;
            Array.prototype.forEach.call(activeTable.querySelectorAll("tr"), function (tr) {
              var targetCell = tr.children[colIdx] || tr.lastElementChild;
              if (targetCell) targetCell.remove();
            });
            if (activeRow && activeRow.cells && activeRow.cells.length) {
              focusTableCell(activeRow.cells[Math.min(colIdx, activeRow.cells.length - 1)]);
            }
            preview.dispatchEvent(new Event("input"));
            updateActiveTools();
          },
          "col-del",
          function () {
            if (!activeTable) return;
            var maxCols = (tabSummary && tabSummary.max_table_cols) || 6;
            var curCols = activeTable.querySelector("tr") ? activeTable.querySelector("tr").children.length : 0;
            if (curCols >= maxCols) return;
            var insertIdx = activeCell && activeCell.cellIndex >= 0 ? activeCell.cellIndex + 1 : curCols;
            Array.prototype.forEach.call(activeTable.querySelectorAll("tr"), function (tr) {
              var isHead = tr.parentNode && tr.parentNode.tagName.toLowerCase() === "thead";
              var cell = document.createElement(isHead ? "th" : "td");
              cell.textContent = isHead ? "Column" : "Value";
              tr.insertBefore(cell, tr.children[insertIdx] || null);
            });
            if (activeRow && activeRow.cells && activeRow.cells[insertIdx]) {
              focusTableCell(activeRow.cells[insertIdx]);
            }
            preview.dispatchEvent(new Event("input"));
            updateActiveTools();
          },
          "col-add"
        ));

        var hintEl = document.createElement("span");
        hintEl.className = "edu-edit-hint";
        hintEl.textContent = "Cmd/Ctrl+S · Type /";
        toolbar.appendChild(toolsRow);
        toolbar.appendChild(tableTools);
        toolbar.appendChild(hintEl);

        var slashMenu = document.createElement("div");
        slashMenu.className = "edu-edit-slash-menu";
        [
          ["Page Brief", "> brief", function () {
            var h1El = preview.querySelector("h1");
            if (preview.querySelector(".edu-edit-brief-block")) return;
            var tmp = document.createElement("div");
            tmp.innerHTML = buildBriefBlockHtml("<p><strong>Owner:</strong> Institutional Research</p><p><strong>Audience:</strong> Campus Analysts &amp; Leadership</p><p><strong>Scope:</strong> Summarize governance scope here</p>");
            var blk = tmp.firstElementChild;
            if (h1El && h1El.parentNode) h1El.parentNode.insertBefore(blk, h1El.nextSibling);
            else preview.insertBefore(blk, preview.firstChild);
          }],
          ["SQL Recipe", "## + sql", function () { insertNewSectionBlock(); }],
          ["Table", "| col |", function () { document.execCommand("insertHTML", false, "<table><thead><tr><th>Column</th><th>Rule</th></tr></thead><tbody><tr><td>term_code</td><td>Description</td></tr></tbody></table><p></p>"); }],
          ["Code Block", "```sql", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("sql", "SELECT 1;") + "<p></p>"); }],
          ["Callout", "!!! info", function () { document.execCommand("insertHTML", false, buildCalloutHtml('info "Note"', "<p>Guidance</p>") + "<p></p>"); }],
          ["Collapsible Detail", "??? note", function () { document.execCommand("insertHTML", false, buildDetailsHtml('note "Details"', false, "<p>Details</p>") + "<p></p>"); }],
          ["Mermaid Diagram", "```mermaid", function () { document.execCommand("insertHTML", false, buildCodeBlockHtml("mermaid", "flowchart LR\n  A --> B") + "<p></p>"); }],
          ["Checklist", "- [ ]", function () { document.execCommand("insertHTML", false, '<ul class="edu-task-list"><li data-task="1"><input type="checkbox" /> Task</li></ul><p></p>'); }],
          ["Math Block", "$$ ... $$", function () { document.execCommand("insertHTML", false, '<div class="edu-edit-math-block" data-math-block="1">x = y</div><p></p>'); }]
        ].forEach(function (item) {
          var sb = document.createElement("button");
          sb.type = "button";
          sb.className = "edu-slash-item";
          sb.innerHTML = "<span>" + item[0] + '</span><span class="edu-slash-code">' + item[1] + "</span>";
          sb.onclick = function () {
            slashMenu.classList.remove("open");
            var sel = window.getSelection();
            if (sel && sel.anchorNode && sel.anchorNode.nodeType === 3 && /^\s*\/\s*$/.test(sel.anchorNode.nodeValue || "")) {
              sel.anchorNode.nodeValue = "";
            }
            item[2]();
            preview.dispatchEvent(new Event("input"));
          };
          slashMenu.appendChild(sb);
        });
        mainPane.appendChild(slashMenu);

        preview.addEventListener("keyup", function () {
          if (currentMode === "markdown") return;
          var sel = window.getSelection();
          var txt = sel && sel.anchorNode && sel.anchorNode.nodeType === 3 ? (sel.anchorNode.nodeValue || "").trim() : "";
          if (txt === "/") {
            var rect = sel.getRangeAt(0).getBoundingClientRect();
            var paneRect = mainPane.getBoundingClientRect();
            slashMenu.style.top = Math.max(46, rect.bottom - paneRect.top + 6) + "px";
            slashMenu.style.left = Math.max(24, rect.left - paneRect.left) + "px";
            slashMenu.classList.add("open");
          } else {
            slashMenu.classList.remove("open");
          }
        });

        function updateActiveTools() {
          if (currentMode === "markdown") {
            tableTools.classList.remove("open");
            return;
          }
          try {
            if (toolBtnMap.bold) toolBtnMap.bold.classList.toggle("active", document.queryCommandState("bold"));
            if (toolBtnMap.italic) toolBtnMap.italic.classList.toggle("active", document.queryCommandState("italic"));
            if (toolBtnMap.list) toolBtnMap.list.classList.toggle("active", document.queryCommandState("insertUnorderedList"));
            if (toolBtnMap.ol) toolBtnMap.ol.classList.toggle("active", document.queryCommandState("insertOrderedList"));
            var blk = String(document.queryCommandValue("formatBlock") || "").toLowerCase();
            if (toolBtnMap.h2) toolBtnMap.h2.classList.toggle("active", blk === "h2");
            if (toolBtnMap.h3) toolBtnMap.h3.classList.toggle("active", blk === "h3");
            var sel = window.getSelection();
            var anchorEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            activeTable = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("table") : null;
            activeRow = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("tr") : null;
            activeCell = anchorEl && preview.contains(anchorEl) ? anchorEl.closest("td, th") : null;
            tableTools.classList.toggle("open", Boolean(activeTable));
            if (activeTable) {
              var maxCols = (tabSummary && tabSummary.max_table_cols) || 6;
              var curCols = activeTable.querySelector("tr") ? activeTable.querySelector("tr").children.length : 0;
              var tbodyEl = activeTable.querySelector("tbody") || activeTable;
              var bodyRowCount = tbodyEl.querySelectorAll("tr").length;
              Array.prototype.forEach.call(tableTools.querySelectorAll("button"), function (b) {
                var act = b.dataset.tableAction || "";
                if (act === "col-add") {
                  b.disabled = curCols >= maxCols;
                  b.title = curCols >= maxCols ? ("Max " + maxCols + " columns so tables fit cleanly on screen") : "Add column";
                } else if (act === "col-del") {
                  b.disabled = curCols <= 1;
                } else if (act === "row-del") {
                  b.disabled = bodyRowCount <= 1;
                }
              });
            }
          } catch (_e) {}
        }
        document.addEventListener("selectionchange", updateActiveTools);

        body.appendChild(ta);
        if (mastInfo.masthead) {
          var visualCol = document.createElement("div");
          visualCol.className = "edu-edit-visual-col";
          var mastBar = document.createElement("div");
          mastBar.className = "edu-edit-masthead-box";
          mastBar.innerHTML =
            '<div class="edu-edit-card-grid-bar"><span class="edu-edit-card-grid-pill">Page Masthead</span><span class="edu-edit-card-grid-hint">Header banner rendered at top of page</span></div>' +
            '<div class="edu-edit-masthead-fields">' +
            '<label class="edu-edit-card-lbl">Kicker</label><input class="edu-edit-mh-kicker" type="text" value="' + escHtml(mastInfo.masthead.kicker) + '">' +
            '<label class="edu-edit-card-lbl">Page Title (H1)</label><input class="edu-edit-mh-title" type="text" value="' + escHtml(mastInfo.masthead.title) + '">' +
            '<label class="edu-edit-card-lbl">Subtitle</label><textarea class="edu-edit-mh-sub" rows="2">' + escHtml(mastInfo.masthead.sub) + '</textarea>' +
            "</div>";
          mastBar.addEventListener("input", function () {
            prefix = serializeMastheadBlock(
              mastBar.querySelector(".edu-edit-mh-kicker").value,
              mastBar.querySelector(".edu-edit-mh-title").value,
              mastBar.querySelector(".edu-edit-mh-sub").value
            );
            markDirty();
          });
          visualCol.appendChild(mastBar);
          visualCol.appendChild(preview);
          body.appendChild(visualCol);
        } else {
          body.appendChild(preview);
        }

        function doSave() {
          if (!isDirty) return;
          if (lockCtrl && lockCtrl.getState() === "overwritten") {
            showLockNotice("This page was updated by another user while idle. Reload before publishing.", true);
            return;
          }
          saveBtn.disabled = true;
          saveBtn.textContent = "Publishing...";
          fetch("/cookbook-api/save", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ path: mdPath, content: prefix + ta.value, expected_revision: baseRev ? Number(baseRev) : undefined })
          })
            .then(function (resp) {
              if (resp.status === 409) {
                if (lockCtrl) lockCtrl.markOverwritten();
                throw new Error("Updated by another user while idle — click Reload latest.");
              }
              if (!resp.ok) return resp.text().then(function (t) { throw new Error(t || resp.statusText); });
              return resp.json();
            })
            .then(function () {
              isDirty = false;
              saveBtn.textContent = "Published ✓";
              setTimeout(function () {
                cleanupModal();
                saveReloadPositionAndReload();
              }, 200);
            })
            .catch(function (err) {
              alert("Publish error: " + err.message);
              saveBtn.disabled = false;
              saveBtn.textContent = isDirty ? "Publish ●" : "Publish";
            });
        }
        saveBtn.onclick = doSave;

        function onModalKeydown(ev) {
          var mod = ev.metaKey || ev.ctrlKey;
          var k = ev.key.toLowerCase();
          if (mod && k === "s") {
            ev.preventDefault();
            doSave();
          } else if (mod && k === "b" && toolBtnMap.bold) {
            ev.preventDefault();
            toolBtnMap.bold.click();
          } else if (mod && k === "i" && toolBtnMap.italic) {
            ev.preventDefault();
            toolBtnMap.italic.click();
          } else if (mod && k === "e" && toolBtnMap.code) {
            ev.preventDefault();
            toolBtnMap.code.click();
          } else if (mod && k === "k" && toolBtnMap.link) {
            ev.preventDefault();
            toolBtnMap.link.click();
          } else if (ev.key === "Tab") {
            var sel = window.getSelection();
            var selEl = sel && sel.anchorNode ? (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement) : null;
            var inPre = currentMode !== "markdown" && Boolean(selEl && preview.contains(selEl) && selEl.closest && selEl.closest("pre"));
            if (document.activeElement === ta) {
              ev.preventDefault();
              wrapOrInsert(ta, "  ", "", "");
            } else if (inPre) {
              ev.preventDefault();
              document.execCommand("insertText", false, "  ");
              preview.dispatchEvent(new Event("input"));
            }
          } else if (ev.key === "Escape") {
            if (slashMenu.classList.contains("open")) {
              ev.preventDefault();
              slashMenu.classList.remove("open");
            } else if (inlineForm.classList.contains("open")) {
              ev.preventDefault();
              inlineForm.className = "edu-edit-inline-form";
            } else {
              ev.preventDefault();
              tryClose();
            }
          }
        }
        document.addEventListener("keydown", onModalKeydown);

        mainPane.appendChild(inlineForm);
        mainPane.appendChild(toolbar);
        mainPane.appendChild(body);
        sheetBody.appendChild(rail);
        sheetBody.appendChild(mainPane);
        modal.appendChild(header);
        modal.appendChild(lockNotice);
        modal.appendChild(sheetBody);
        backdrop.appendChild(modal);
        document.body.appendChild(backdrop);
        if (openWithNewSection) {
          insertNewSectionBlock();
        } else {
          preview.focus({ preventScroll: true });
          var vcol = modal.querySelector(".edu-edit-visual-col");
          if (vcol) vcol.scrollTop = 0;
        }
      })
      .catch(function (err) {
        alert(err.message);
      });
  }

