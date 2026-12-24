  function escHtml(s) {
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function splitMarkdownTableRow(ln) {
    var s = String(ln || "").trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|")) s = s.slice(0, -1);
    var cells = [];
    var cur = "";
    var inCode = false;
    for (var i = 0; i < s.length; i++) {
      var ch = s[i];
      if (ch === "\\" && i + 1 < s.length) {
        cur += ch + s[i + 1];
        i++;
        continue;
      }
      if (ch === "`") {
        inCode = !inCode;
        cur += ch;
        continue;
      }
      if (ch === "|" && !inCode) {
        cells.push(cur.trim());
        cur = "";
        continue;
      }
      cur += ch;
    }
    cells.push(cur.trim());
    return cells;
  }

  function sanitizeHref(rawUrl) {
    var trimmed = String(rawUrl || "").trim();
    if (!trimmed) return "#";
    var lower = trimmed.toLowerCase();
    if (
      lower.startsWith("http://") ||
      lower.startsWith("https://") ||
      lower.startsWith("mailto:") ||
      trimmed.startsWith("/") ||
      trimmed.startsWith("./") ||
      trimmed.startsWith("../") ||
      trimmed.startsWith("#")
    ) {
      return trimmed;
    }
    // Allow plain relative page paths (no scheme colon before slash/query/fragment).
    var colonIdx = trimmed.indexOf(":");
    var slashIdx = trimmed.indexOf("/");
    var hashIdx = trimmed.indexOf("#");
    var qIdx = trimmed.indexOf("?");
    var firstDelim = [slashIdx, hashIdx, qIdx].filter(function (n) { return n !== -1; }).reduce(function (a, b) { return Math.min(a, b); }, Infinity);
    if (colonIdx === -1 || colonIdx > firstDelim) {
      return trimmed;
    }
    return "#";
  }

  function inlineMd(s) {
    var codeTokens = [];
    var masked = String(s || "").replace(/`([^`]+)`/g, function (_m, inner) {
      var idx = codeTokens.length;
      codeTokens.push('<code spellcheck="false">' + escHtml(inner) + "</code>");
      return "\u0000EDU_CODE_" + idx + "\u0000";
    });
    var out = escHtml(masked);
    out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    out = out.replace(/\*([^*]+)\*/g, "<em>$1</em>");
    out = out.replace(/\[([^\]]+)\]\(([^)]+)\)/g, function (_m, label, url) {
      return '<a href="' + escHtml(sanitizeHref(url)) + '">' + label + "</a>";
    });
    out = out.replace(/\u0000EDU_CODE_(\d+)\u0000/g, function (_m, idx) {
      return codeTokens[Number(idx)] || "";
    });
    return out;
  }

  function buildCodeBlockHtml(lang, codeText) {
    var cleanLang = (lang || "sql").trim().toLowerCase() || "text";
    var langs = ["sql", "bash", "python", "yaml", "json", "mermaid", "text"];
    if (langs.indexOf(cleanLang) === -1) langs.unshift(cleanLang);
    var opts = langs.map(function (l) {
      return '<option value="' + escHtml(l) + '"' + (l === cleanLang ? " selected" : "") + ">" + escHtml(l) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-code-wrap" data-lang="' + escHtml(cleanLang) + '">' +
      '<select class="edu-edit-lang-pill" contenteditable="false" aria-label="Code language">' + opts + "</select>" +
      '<pre data-lang="' + escHtml(cleanLang) + '" spellcheck="false"><code spellcheck="false">' + escHtml(codeText) + "</code></pre>" +
      "</div>"
    );
  }

  function buildCalloutHtml(admHead, innerHtml) {
    var m = String(admHead || 'info "Note"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "info";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["info", "warning", "tip", "note", "danger"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-callout" data-admonition-head="' + escHtml(admHead) + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<select class="edu-edit-block-select" aria-label="Callout type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Callout title" aria-label="Callout title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove callout" aria-label="Remove callout">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-callout-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildDetailsHtml(detHead, openByDefault, innerHtml) {
    var m = String(detHead || 'note "Details"').match(/^([a-zA-Z0-9_-]+)\s*(?:"([\s\S]*)")?$/);
    var kind = (m && m[1]) ? m[1].toLowerCase() : "note";
    var titleTxt = (m && m[2] !== undefined) ? m[2] : "";
    var kinds = ["note", "info", "example", "tip", "warning"];
    if (kinds.indexOf(kind) === -1) kinds.unshift(kind);
    var opts = kinds.map(function (k) {
      return '<option value="' + escHtml(k) + '"' + (k === kind ? " selected" : "") + ">" + escHtml(k) + "</option>";
    }).join("");
    return (
      '<div class="edu-edit-details-block" data-details-head="' + escHtml(detHead) + '" data-details-open="' + (openByDefault ? "1" : "0") + '">' +
      '<div class="edu-edit-callout-head" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Detail</span>' +
      '<select class="edu-edit-block-select" aria-label="Detail type">' + opts + "</select>" +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(titleTxt) + '" placeholder="Collapsible detail title" aria-label="Collapsible detail title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove detail block" aria-label="Remove detail block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-details-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function buildBriefBlockHtml(innerHtml) {
    return (
      '<div class="edu-edit-brief-block" data-edu-brief="1">' +
      '<div class="edu-edit-brief-head" contenteditable="false">' +
      '<span class="edu-edit-brief-pill">Brief</span>' +
      '<span class="edu-edit-brief-hint">Collapsible header brief shown under the page title</span>' +
      '<button type="button" class="edu-edit-block-remove" title="Remove page brief" aria-label="Remove page brief">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-brief-body">' + (innerHtml || "<p><strong>Owner:</strong> Institutional Research</p>") + "</div></div>"
    );
  }

  function buildTabBlockHtml(tabTitle, innerHtml) {
    return (
      '<div class="edu-edit-tab-block" data-tab-title="' + escHtml(tabTitle) + '">' +
      '<div class="edu-edit-tab-badge" contenteditable="false">' +
      '<span class="edu-edit-tab-pill">Tab</span>' +
      '<input class="edu-edit-block-input" type="text" value="' + escHtml(tabTitle) + '" placeholder="Tab title" aria-label="Tab title">' +
      '<button type="button" class="edu-edit-block-remove" title="Remove tab block" aria-label="Remove tab block">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-tab-body">' + (innerHtml || "<p></p>") + "</div></div>"
    );
  }

  function parseGridCardsMd(rawBlock) {
    var innerLines = String(rawBlock || "").split(/\r?\n/);
    if (innerLines.length && /^<div class="grid cards"/.test(innerLines[0].trim())) innerLines.shift();
    if (innerLines.length && innerLines[innerLines.length - 1].trim() === "</div>") innerLines.pop();
    var chunks = [];
    var cur = null;
    for (var i = 0; i < innerLines.length; i++) {
      var l = innerLines[i];
      if (/^-\s+/.test(l)) {
        if (cur) chunks.push(cur);
        cur = [l];
      } else if (cur) {
        cur.push(l);
      }
    }
    if (cur) chunks.push(cur);
    return chunks.map(function (lines) {
      var head = lines[0].replace(/^-\s+/, "").trim();
      var icon = "";
      var title = head;
      var hm = head.match(/^(:[a-z0-9_-]+:(?:\{[^}]*\})?)\s+\*\*(.+)\*\*$/i);
      if (hm) {
        icon = hm[1].trim();
        title = hm[2].trim();
      } else {
        var tm = head.match(/^\*\*(.+)\*\*$/);
        if (tm) title = tm[1].trim();
      }
      var rest = lines.slice(1).map(function (x) { return x.replace(/^    /, ""); });
      var paras = [];
      var buf = [];
      for (var j = 0; j < rest.length; j++) {
        var rl = rest[j].trim();
        if (rl === "---") continue;
        if (!rl) {
          if (buf.length) { paras.push(buf.join(" ")); buf = []; }
        } else {
          buf.push(rl);
        }
      }
      if (buf.length) paras.push(buf.join(" "));
      var body = "";
      var links = "";
      if (paras.length >= 2) {
        links = paras[paras.length - 1];
        body = paras.slice(0, -1).join("\n\n");
      } else if (paras.length === 1) {
        body = paras[0];
      }
      return { icon: icon, title: title, body: body, links: links };
    });
  }

  function buildSingleCardItemHtml(card) {
    return (
      '<div class="edu-edit-grid-card-item">' +
      '<div class="edu-edit-grid-card-head" contenteditable="false">' +
      '<input class="edu-edit-card-title" type="text" value="' + escHtml(card.title || "") + '" placeholder="Card title" aria-label="Card title">' +
      '<button type="button" class="edu-edit-card-remove" title="Remove card" aria-label="Remove card">&times;</button>' +
      "</div>" +
      '<div class="edu-edit-card-body-wrap" contenteditable="false">' +
      '<label class="edu-edit-card-lbl">Description</label>' +
      '<textarea class="edu-edit-card-body" rows="3" placeholder="Card description (Markdown supported)...">' + escHtml(card.body || "") + "</textarea>" +
      '<label class="edu-edit-card-lbl">Footer Links</label>' +
      '<input class="edu-edit-card-links" type="text" value="' + escHtml(card.links || "") + '" placeholder="[Link Label](path/to/page.md) · [Second](other.md)">' +
      '<label class="edu-edit-card-lbl">Icon Token</label>' +
      '<input class="edu-edit-card-icon" type="text" value="' + escHtml(card.icon || ":lucide-file-text:{ .lg .middle }") + '" placeholder=":lucide-icon:{ .lg .middle }" aria-label="Card icon">' +
      "</div></div>"
    );
  }

  function buildCardGridBlockHtml(rawBlock) {
    var cards = parseGridCardsMd(rawBlock);
    if (!cards.length) cards = [{ icon: ":lucide-file-text:{ .lg .middle }", title: "New Card", body: "Describe this area.", links: "" }];
    return (
      '<div class="edu-edit-card-grid" contenteditable="false">' +
      '<div class="edu-edit-card-grid-bar">' +
      '<span class="edu-edit-card-grid-pill">Card Grid</span>' +
      '<span class="edu-edit-card-grid-hint">Edit cards inline · syncs live with Split &amp; Markdown</span>' +
      '<button type="button" class="edu-edit-card-add">+ Add Card</button>' +
      "</div>" +
      '<div class="edu-edit-card-grid-items">' +
      cards.map(buildSingleCardItemHtml).join("") +
      "</div></div>"
    );
  }

  function serializeCardGridNode(node) {
    var items = node.querySelectorAll(".edu-edit-grid-card-item");
    var out = ['<div class="grid cards" markdown>'];
    Array.prototype.forEach.call(items, function (item) {
      var icon = ((item.querySelector(".edu-edit-card-icon") || {}).value || "").trim();
      var title = ((item.querySelector(".edu-edit-card-title") || {}).value || "").trim() || "Untitled Card";
      var body = ((item.querySelector(".edu-edit-card-body") || {}).value || "").trim();
      var links = ((item.querySelector(".edu-edit-card-links") || {}).value || "").trim();
      var headerLine = "-   " + (icon ? icon + " " : "") + "**" + title + "**";
      out.push("");
      out.push(headerLine);
      out.push("");
      out.push("    ---");
      if (body) {
        out.push("");
        body.split(/\r?\n/).forEach(function (bl) {
          out.push(bl.trim() ? "    " + bl.trim() : "");
        });
      }
      if (links) {
        out.push("");
        out.push("    " + links);
      }
    });
    out.push("");
    out.push("</div>");
    return out.join("\n");
  }

  function extractBalancedMasthead(raw) {
    var m = String(raw || "").match(/^<div class="edu-masthead"[^>]*>/);
    if (!m) return { prefix: "", bodyText: raw, masthead: null };
    var idx = m[0].length;
    var depth = 1;
    var re = /<\/?div\b[^>]*>/gi;
    re.lastIndex = idx;
    var tok;
    while ((tok = re.exec(raw)) !== null) {
      if (tok[0].slice(0, 2).toLowerCase() === "</") depth--;
      else depth++;
      if (depth === 0) {
        var endPos = re.lastIndex;
        while (endPos < raw.length && (raw[endPos] === "\n" || raw[endPos] === "\r" || raw[endPos] === " ")) endPos++;
        var full = raw.slice(0, endPos);
        var kickerM = full.match(/<div class="edu-masthead-kicker">([\s\S]*?)<\/div>/i);
        var h1M = full.match(/<h1>([\s\S]*?)<\/h1>/i);
        var subM = full.match(/<p class="edu-masthead-sub">([\s\S]*?)<\/p>/i);
        return {
          prefix: full,
          bodyText: raw.slice(endPos),
          masthead: {
            kicker: kickerM
              ? kickerM[1]
                  .replace(/&(?:amp|bull);/g, function (ent) {
                    return ent === "&bull;" ? "•" : "&";
                  })
                  .trim()
              : "",
            title: h1M ? h1M[1].trim() : "",
            sub: subM ? subM[1].trim() : ""
          }
        };
      }
    }
    return { prefix: "", bodyText: raw, masthead: null };
  }

  function serializeMastheadBlock(kicker, title, sub) {
    var kEsc = escHtml(kicker || "").replace(/•/g, "&bull;");
    return (
      '<div class="edu-masthead" markdown>\n' +
      '<div class="edu-masthead-kicker">' + kEsc + '</div>\n' +
      '<h1>' + escHtml(title || "") + '</h1>\n' +
      '<p class="edu-masthead-sub">' + escHtml(sub || "") + '</p>\n' +
      '</div>\n\n'
    );
  }

  function renderMarkdownPreview(md) {
    var lines = String(md || "").split(/\r?\n/);
    var html = [];
    var inCode = false;
    var codeLang = "";
    var codeBuf = [];
    var inMath = false;
    var mathBuf = [];
    var inTable = false;
    var listKind = "";
    var inRawGrid = false;
    var rawGridBuf = [];

    function closeLists() {
      if (listKind === "ul") { html.push("</ul>"); listKind = ""; }
      else if (listKind === "ol") { html.push("</ol>"); listKind = ""; }
    }

    for (var i = 0; i < lines.length; i++) {
      var ln = lines[i];
      if (!inCode && !inMath && /^<div class="grid cards"/.test(ln.trim())) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        inRawGrid = true;
        rawGridBuf = [ln];
        continue;
      }
      if (inRawGrid) {
        rawGridBuf.push(ln);
        if (ln.trim() === "</div>") {
          inRawGrid = false;
          html.push(buildCardGridBlockHtml(rawGridBuf.join("\n")));
        }
        continue;
      }
      if (!inCode && /^\s*\$\$\s*$/.test(ln)) {
        closeLists();
        if (inTable) { html.push("</tbody></table>"); inTable = false; }
        if (!inMath) {
          inMath = true;
          mathBuf = [];
        } else {
          inMath = false;
          html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
        }
        continue;
      }
      if (inMath) {
        mathBuf.push(ln);
        continue;
      }
      if (/^\s*```/.test(ln)) {
        if (!inCode) {
          closeLists();
          if (inTable) { html.push("</tbody></table>"); inTable = false; }
          inCode = true;
          codeLang = ln.replace(/^\s*```/, "").trim();
          codeBuf = [];
        } else {
          inCode = false;
          html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
        }
        continue;
      }
      if (inCode) {
        codeBuf.push(ln);
        continue;
      }
      if (/^\s*\|.+\|\s*$/.test(ln)) {
        closeLists();
        var cells = splitMarkdownTableRow(ln);
        if (cells.every(function (c) { return /^:?--+?:?$/.test(c); })) continue;
        if (!inTable) {
          inTable = true;
          html.push("<table><thead><tr>" + cells.map(function (c) { return "<th>" + inlineMd(c) + "</th>"; }).join("") + "</tr></thead><tbody>");
        } else {
          html.push("<tr>" + cells.map(function (c) { return "<td>" + inlineMd(c) + "</td>"; }).join("") + "</tr>");
        }
        continue;
      }
      if (inTable) { html.push("</tbody></table>"); inTable = false; }
      if (/^[-*]\s+\[( |x|X)\]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push('<ul class="edu-task-list">'); listKind = "ul"; }
        var checked = /^[-*]\s+\[(x|X)\]/.test(ln);
        var taskTxt = ln.replace(/^[-*]\s+\[( |x|X)\]\s+/, "");
        html.push('<li data-task="1"><input type="checkbox"' + (checked ? " checked" : "") + ' /> ' + inlineMd(taskTxt) + "</li>");
        continue;
      }
      if (/^[-*]\s+/.test(ln)) {
        if (listKind !== "ul") { closeLists(); html.push("<ul>"); listKind = "ul"; }
        html.push("<li>" + inlineMd(ln.replace(/^[-*]\s+/, "")) + "</li>");
        continue;
      }
      if (/^\d+\.\s+/.test(ln)) {
        if (listKind !== "ol") { closeLists(); html.push("<ol>"); listKind = "ol"; }
        html.push("<li>" + inlineMd(ln.replace(/^\d+\.\s+/, "")) + "</li>");
        continue;
      }
      closeLists();
      if (/^---\s*$/.test(ln)) { html.push("<hr />"); continue; }
      if (/^###\s+/.test(ln)) { html.push("<h3>" + inlineMd(ln.replace(/^###\s+/, "")) + "</h3>"); continue; }
      if (/^##\s+/.test(ln)) { html.push("<h2>" + inlineMd(ln.replace(/^##\s+/, "")) + "</h2>"); continue; }
      if (/^#\s+/.test(ln)) { html.push("<h1>" + inlineMd(ln.replace(/^#\s+/, "")) + "</h1>"); continue; }
      if (/^!!!\s+/.test(ln)) {
        var admHead = ln.replace(/^!!!\s+/, "").trim();
        var admBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          admBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var admInner = admBodyLines.length ? renderMarkdownPreview(admBodyLines.join("\n")) : "<p></p>";
        html.push(buildCalloutHtml(admHead, admInner));
        continue;
      }
      if (/^\?\?\?\+?\s+/.test(ln)) {
        var openByDef = /^\?\?\?\+/.test(ln);
        var detHead = ln.replace(/^\?\?\?\+?\s+/, "").trim();
        var detBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          detBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var detInner = detBodyLines.length ? renderMarkdownPreview(detBodyLines.join("\n")) : "<p></p>";
        html.push(buildDetailsHtml(detHead, openByDef, detInner));
        continue;
      }
      if (/^===\s+/.test(ln)) {
        var tabTitle = ln.replace(/^===\s+/, "").trim().replace(/^"(.*)"$/, "$1");
        var tabBodyLines = [];
        while (i + 1 < lines.length && (/^    /.test(lines[i + 1]) || !lines[i + 1].trim())) {
          if (!lines[i + 1].trim() && (i + 2 >= lines.length || !/^    /.test(lines[i + 2]))) break;
          i++;
          tabBodyLines.push(lines[i].replace(/^    /, ""));
        }
        var tabInner = tabBodyLines.length ? renderMarkdownPreview(tabBodyLines.join("\n")) : "<p></p>";
        html.push(buildTabBlockHtml(tabTitle, tabInner));
        continue;
      }
      if (/^>\s*/.test(ln)) {
        var qLines = [];
        while (i < lines.length && /^>\s*/.test(lines[i])) {
          var qText = lines[i].replace(/^>\s?/, "").replace(/\s+$/, "");
          if (qText) qLines.push(qText);
          i++;
        }
        i--;
        var isLeadingBrief = html.length === 1 && /^<h1\b/i.test(html[0]);
        if (isLeadingBrief) {
          html.push(buildBriefBlockHtml(qLines.map(function (ql) { return "<p>" + inlineMd(ql) + "</p>"; }).join("")));
        } else {
          html.push("<blockquote>" + qLines.map(inlineMd).join("<br>") + "</blockquote>");
        }
        continue;
      }
      if (!ln.trim()) continue;
      html.push("<p>" + inlineMd(ln) + "</p>");
    }
    if (inCode) html.push(buildCodeBlockHtml(codeLang, codeBuf.join("\n")));
    if (inMath) html.push('<div class="edu-edit-math-block" data-math-block="1">' + escHtml(mathBuf.join("\n")) + "</div>");
    closeLists();
    if (inTable) html.push("</tbody></table>");
    return html.join("\n");
  }

  function inlineNodeToMd(node) {
    if (node.nodeType === 3) return node.nodeValue || "";
    if (node.nodeType !== 1) return "";
    var tag = node.tagName.toLowerCase();
    if (tag === "input" && node.type === "checkbox") return "";
    var inner = Array.prototype.map.call(node.childNodes, inlineNodeToMd).join("");
    if (tag === "strong" || tag === "b") return "**" + inner + "**";
    if (tag === "em" || tag === "i") return "*" + inner + "*";
    if (tag === "code") return "`" + inner + "`";
    if (tag === "a") return "[" + inner + "](" + (node.getAttribute("href") || "") + ")";
    if (tag === "br") return " ";
    return inner;
  }

  function htmlToMarkdown(root) {
    var blocks = [];
    Array.prototype.forEach.call(root.childNodes, function (node) {
      if (node.nodeType === 3) {
        var txt = (node.nodeValue || "").trim();
        if (txt) blocks.push(txt);
        return;
      }
      if (node.nodeType !== 1) return;
      if (node.classList && node.classList.contains("edu-edit-card-grid")) {
        blocks.push(serializeCardGridNode(node));
      } else if (node.dataset && node.dataset.rawMd) {
        blocks.push(node.dataset.rawMd);
        return;
      }
      var tag = node.tagName.toLowerCase();
      if (tag === "h1") { blocks.push("# " + inlineNodeToMd(node).trim()); }
      else if (tag === "h2") { blocks.push("## " + inlineNodeToMd(node).trim()); }
      else if (tag === "h3") { blocks.push("### " + inlineNodeToMd(node).trim()); }
      else if (tag === "h4") { blocks.push("=== " + inlineNodeToMd(node).trim()); }
      else if (tag === "hr") { blocks.push("---"); }
      else if (tag === "blockquote") { blocks.push("> " + inlineNodeToMd(node).trim()); }
      else if (tag === "ul") {
        var items = Array.prototype.map.call(node.children, function (li) {
          var cb = li.querySelector('input[type="checkbox"]');
          if (cb) return "- [" + (cb.checked ? "x" : " ") + "] " + inlineNodeToMd(li).trim();
          return "- " + inlineNodeToMd(li).trim();
        });
        if (items.length) blocks.push(items.join("\n"));
      } else if (tag === "ol") {
        var oitems = Array.prototype.map.call(node.children, function (li, idx) {
          return (idx + 1) + ". " + inlineNodeToMd(li).trim();
        });
        if (oitems.length) blocks.push(oitems.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-code-wrap")) {
        var preEl = node.querySelector("pre");
        var selEl = node.querySelector(".edu-edit-lang-pill");
        var lang = (selEl ? selEl.value : (preEl ? preEl.getAttribute("data-lang") : "")) || "";
        var codeText = ((preEl ? preEl.textContent : "") || "").replace(/\n+$/, "");
        blocks.push("```" + lang + "\n" + codeText + "\n```");
      } else if (tag === "pre") {
        var plang = node.getAttribute("data-lang") || "";
        var pcode = (node.textContent || "").replace(/\n+$/, "");
        blocks.push("```" + plang + "\n" + pcode + "\n```");
      } else if (node.classList && node.classList.contains("edu-edit-math-block")) {
        blocks.push("$$\n" + (node.textContent || "").trim() + "\n$$");
      } else if (tag === "table") {
        var rows = [];
        var ths = Array.prototype.map.call(node.querySelectorAll("thead th"), function (th) { return inlineNodeToMd(th).trim(); });
        if (ths.length) {
          rows.push("| " + ths.join(" | ") + " |");
          rows.push("| " + ths.map(function () { return ":---"; }).join(" | ") + " |");
        }
        Array.prototype.forEach.call(node.querySelectorAll("tbody tr"), function (tr) {
          var tds = Array.prototype.map.call(tr.querySelectorAll("td"), function (td) { return inlineNodeToMd(td).trim(); });
          if (tds.length) rows.push("| " + tds.join(" | ") + " |");
        });
        if (rows.length) blocks.push(rows.join("\n"));
      } else if (node.classList && node.classList.contains("edu-edit-brief-block")) {
        var briefBodyEl = node.querySelector(".edu-edit-brief-body") || node;
        var briefMd = htmlToMarkdown(briefBodyEl).trim();
        var briefLines = briefMd.split(/\r?\n/).map(function (l) { return l.trim(); }).filter(Boolean);
        if (briefLines.length) {
          blocks.push(briefLines.map(function (l, idx) {
            return "> " + l + (idx < briefLines.length - 1 ? "  " : "");
          }).join("\n"));
        }
      } else if (node.classList && node.classList.contains("edu-edit-callout")) {
        var admHead = node.getAttribute("data-admonition-head") || 'info "Note"';
        var admBodyEl = node.querySelector(".edu-edit-callout-body") || node;
        var admMd = htmlToMarkdown(admBodyEl).trim();
        var admIndented = admMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push("!!! " + admHead + (admIndented ? "\n" + admIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-details-block")) {
        var detHead = node.getAttribute("data-details-head") || 'note "Details"';
        var detPrefix = node.getAttribute("data-details-open") === "1" ? "???+ " : "??? ";
        var detBodyEl = node.querySelector(".edu-edit-details-body") || node;
        var detMd = htmlToMarkdown(detBodyEl).trim();
        var detIndented = detMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push(detPrefix + detHead + (detIndented ? "\n" + detIndented : ""));
      } else if (node.classList && node.classList.contains("edu-edit-tab-block")) {
        var tabT = node.getAttribute("data-tab-title") || "Recipe";
        var tabBodyEl = node.querySelector(".edu-edit-tab-body") || node;
        var tabMd = htmlToMarkdown(tabBodyEl).trim();
        var tabIndented = tabMd.split("\n").map(function (l) { return l ? "    " + l : ""; }).join("\n");
        blocks.push('=== "' + tabT + '"\n\n' + tabIndented);
      } else {
        var p = inlineNodeToMd(node).trim();
        if (p) blocks.push(p);
      }
    });
    return blocks.join("\n\n") + "\n";
  }

  function wrapOrInsert(ta, before, after, placeholder) {
    var start = ta.selectionStart || 0;
    var end = ta.selectionEnd || 0;
    var selected = ta.value.slice(start, end) || placeholder;
    var replacement = before + selected + after;
    ta.value = ta.value.slice(0, start) + replacement + ta.value.slice(end);
    ta.focus();
    ta.selectionStart = start + before.length;
    ta.selectionEnd = start + before.length + selected.length;
    ta.dispatchEvent(new Event("input"));
  }

