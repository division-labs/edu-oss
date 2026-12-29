  var canEdit = false;
  var tabSummary = __TAB_SUMMARY__;
  var editablePages = new Set(__EDITABLE_PAGES__);
  var PLUS_SVG = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>';
  var DELETE_SVG = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18M6 6l12 12"/></svg>';
  var SCROLL_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>';
  var TOP_SCROLL_SVG = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m17 11-5-5-5 5"/><path d="m17 17-5-5-5 5"/></svg>';
  var activeLockPollTimer = null;

  function customTabSlugSet() {
    return new Set((tabSummary && tabSummary.custom_tabs) || []);
  }

  function customPagePathSet() {
    return new Set((tabSummary && tabSummary.custom_pages) || []);
  }

  function deleteCustomTab(slug, title) {
    if (!window.confirm('Delete custom tab "' + (title || slug) + '" and its custom pages?')) return;
    fetch("/cookbook-api/delete-tab", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ slug: slug })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function deleteCustomPage(mdPath, title) {
    if (!window.confirm('Delete custom page "' + (title || mdPath) + '"?')) return;
    fetch("/cookbook-api/delete-page", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: mdPath })
    })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw new Error(j.error || "Failed"); return j; }); })
      .then(function (res) { window.location.href = res.redirect_url || "/cookbook/"; })
      .catch(function (err) { alert(err.message); });
  }

  function resolveCurrentMarkdownPath() {
    var rel = window.location.pathname.replace(/^\/cookbook\/?/, "").replace(/\/$/, "");
    if (!rel) return "index.md";
    if (rel.endsWith(".html")) rel = rel.slice(0, -5);
    var direct = rel + ".md";
    if (editablePages.has(direct)) return direct;
    var idx = rel + "/index.md";
    if (editablePages.has(idx)) return idx;
    return null;
  }

  function resolveActiveSectionSlug() {
    var mdPath = resolveCurrentMarkdownPath() || "cookbook/index.md";
    var prefix = mdPath.split("/")[0];
    if (prefix === "architecture") return mdPath.indexOf("medallion") !== -1 ? "governance" : "runbooks";
    if (prefix === "strategy" || prefix === "onboarding") return "guides";
    if (prefix === "index.md") return "cookbook";
    return prefix;
  }

