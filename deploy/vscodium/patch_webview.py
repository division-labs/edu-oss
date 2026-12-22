r"""Patch VSCodium Reh-Web to serve webviews & extension resources same-origin without external CDN/ServiceWorker."""

from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import re
from html.parser import HTMLParser

OLD_TPL = (
    "https://{{uuid}}.vscode-cdn.net/insider/"
    "ef65ac1ba57f57f2a3961bfe94aa20481caca4c6/out/vs/workbench/contrib/webview/browser/pre/"
)
NEW_TPL = "/ide/stable-{{commit}}/static/out/vs/workbench/contrib/webview/browser/pre/"


class _InlineScriptExtractor(HTMLParser):
    r"""Extract the inner text of the first inline <script> tag without HTML regexes."""

    def __init__(self) -> None:
        """Initialize parser state flags and script text accumulator."""
        super().__init__(convert_charrefs=False)
        self._in_script = False
        self._buf: list[str] = []
        self.first_script: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Begin buffering character data when entering the first ``<script>`` tag.

        Args:
            tag: Lowercased/raw HTML tag name.
            attrs: Attribute ``(name, value)`` pairs on the tag.
        """
        if tag.lower() == "script" and self.first_script is None:
            self._in_script = True
            self._buf.clear()

    def handle_data(self, data: str) -> None:
        """Accumulate raw text inside the active inline ``<script>`` block.

        Args:
            data: Character data chunk emitted by ``HTMLParser``.
        """
        if self._in_script:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        """Finalize ``first_script`` once the opening ``<script>`` closes.

        Args:
            tag: Closing HTML tag name.
        """
        if tag.lower() == "script" and self._in_script:
            self._in_script = False
            if self.first_script is None:
                self.first_script = "".join(self._buf)


def main(vscodium_root: pathlib.Path | None = None) -> None:
    """Rewrite VSCodium Reh-Web assets so notebook webviews run same-origin offline.

    VSCodium webviews normally load extension scripts from
    ``https://{{uuid}}.vscode-cdn.net`` and register a ServiceWorker. Under
    EduOSS's air-gapped ``eduoss_data_internal`` Docker bridge (and Safari's
    strict iframe/ServiceWorker rules), external CDN requests fail. This patch:
      1. Points ``product.json`` and JS templates to same-origin ``/ide/stable-...``.
      2. Exposes ``/remote-fs/*`` in ``server-main.js`` to serve local extension assets.
      3. Rewrites ``workbench.js`` origin & dynamic ``import()`` CDN URLs to ``/remote-fs``.
      4. Updates ``pre/index.html`` to skip & unregister ServiceWorkers on same-host
         parents, allow ``style-src 'unsafe-inline' 'self'`` for Safari, and
         recompute the inline ``<script>`` CSP ``sha256-...`` hash.

    Args:
        vscodium_root: Optional root directory override for unit testing
            (defaults to ``/opt/vscodium`` inside the container image).

    Raises:
        AssertionError: If expected upstream VSCodium JS/HTML anchors are missing.
    """
    # Rewrite `product.json` and compiled JS bundles to use same-origin `/ide/...` webview root.
    root = vscodium_root if vscodium_root is not None else pathlib.Path("/opt/vscodium")
    prod_path = root / "product.json"
    prod_data = json.loads(prod_path.read_text(encoding="utf-8"))
    # Point VSCodium webview content base template to same-origin `/ide/stable-...`.
    prod_data["webviewContentExternalBaseUrlTemplate"] = NEW_TPL
    prod_path.write_text(json.dumps(prod_data, indent=2) + "\n", encoding="utf-8")

    # Replace hardcoded `vscode-cdn.net` webview template URLs across compiled JS bundles.
    for js_file in (root / "out").rglob("*.js"):
        txt = js_file.read_text(encoding="utf-8", errors="ignore")
        # Rewrite only files containing the upstream CDN base URL template.
        if OLD_TPL in txt:
            js_file.write_text(txt.replace(OLD_TPL, NEW_TPL), encoding="utf-8")

    # Expose `/remote-fs/<path>` in VSCodium's static server alongside `/vscode-remote-resource`.
    sm_path = root / "out/server-main.js"
    sm_txt = sm_path.read_text(encoding="utf-8", errors="ignore")
    old_sm = 'if(i==="/vscode-remote-resource"){let s=o.searchParams.getAll("path");if(s.length!==1)return ar(e,n,400,"Bad request.");let a=s[0],l;'
    # Inject `/remote-fs/` prefix branch sharing `server-main.js` path-validation logic.
    new_sm = (
        'if(i==="/vscode-remote-resource"||i.startsWith("/remote-fs/")){'
        'let s=i.startsWith("/remote-fs/")?[decodeURIComponent(i.slice("/remote-fs".length))]:o.searchParams.getAll("path");'
        'if(s.length!==1)return ar(e,n,400,"Bad request.");let a=s[0],l;'
    )
    # Fail fast if upstream `server-main.js` signature shifted; write patched server JS.
    assert old_sm in sm_txt, "Expected server-main.js vscode-remote-resource handler not found"
    sm_path.write_text(sm_txt.replace(old_sm, new_sm), encoding="utf-8")

    # Map same-origin webview origin & ESM dynamic `import()` URLs away from vscode-cdn.net.
    wb_path = root / "out/vs/code/browser/workbench/workbench.js"
    wb_txt = wb_path.read_text(encoding="utf-8", errors="ignore")
    old_orig = '_webviewContentOrigin(e){let t=A.parse(this.webviewContentEndpoint(e));return t.scheme+"://"+t.authority.toLowerCase()}'
    # Keep `http://`/`https://` origins verbatim; fall back to `window.location.origin` for relative endpoints.
    new_orig = (
        '_webviewContentOrigin(e){let t=A.parse(this.webviewContentEndpoint(e));'
        'return(t.scheme==="http"||t.scheme==="https")?t.scheme+"://"+t.authority.toLowerCase():window.location.origin}'
    )
    old_imp = "const __import = (x) => import(x);"
    # Rewrite CDN dynamic module `import()` URLs to relative `/remote-fs/...` path.
    new_imp = (
        'const __import = (x) => import(String(x).replace('
        'new RegExp("^https://[^/]+\\\\.vscode-resource\\\\.vscode-cdn\\\\.net(/.*)$"), '
        '(_, p) => new URL("../../../../../../../../remote-fs" + p.split("?")[0], location.href).href'
        "));"
    )
    # Fail fast if VSCodium upgrade alters minified `workbench.js` hooks.
    assert old_orig in wb_txt and old_imp in wb_txt, "Expected workbench.js symbols not found"
    wb_path.write_text(wb_txt.replace(old_orig, new_orig).replace(old_imp, new_imp), encoding="utf-8")

    # Patch `pre/index.html` to disable/unregister ServiceWorkers on same-host parents.
    idx_path = root / "out/vs/workbench/contrib/webview/browser/pre/index.html"
    s = idx_path.read_text(encoding="utf-8")
    old_sw = "const disableServiceWorker = searchParams.has('disableServiceWorker');"
    # Disable and unregister ServiceWorkers when `parentOrigin` shares the same hostname.
    new_sw = (
        "const disableServiceWorker = searchParams.has('disableServiceWorker') "
        "|| Boolean(searchParams.get('parentOrigin') && location.hostname === new URL(searchParams.get('parentOrigin')).hostname);\n"
        "\t\tif (disableServiceWorker && navigator.serviceWorker && navigator.serviceWorker.getRegistrations) {\n"
        "\t\t\tnavigator.serviceWorker.getRegistrations().then(regs => regs.forEach(r => r.unregister())).catch(() => {});\n"
        "\t\t}"
    )
    # Safari blocks `<link rel="stylesheet">` inside webviews unless 'self' is in style-src.
    old_csp = "style-src 'unsafe-inline';"
    new_csp = "style-src 'unsafe-inline' 'self';"
    old_text = "const text = data.contents;"
    # Rewrite CDN stylesheet/script URLs inside webview HTML when ServiceWorker is disabled.
    new_text = (
        'const text = disableServiceWorker ? data.contents.replace('
        'new RegExp("https://[^\\"\'\\\\s>)]+\\\\.vscode-resource\\\\.vscode-cdn\\\\.net(/(?:(?!&(?:quot|#34|#39|apos|lt|gt);)[^\\"\'\\\\s>)])+)", "g"), '
        '(_, p) => new URL("../../../../../../../../remote-fs" + p.split("?")[0], location.href).href'
        ") : data.contents;"
    )
    # Allow same-host `parentOrigin` check alongside `parentOriginHash` subdomains.
    old_host = "if (hostname === parentOriginHash || hostname.startsWith(parentOriginHash + '.')) {"
    new_host = (
        "if (hostname === parentOriginHash || hostname.startsWith(parentOriginHash + '.') "
        "|| (parentOrigin && hostname === new URL(parentOrigin).hostname)) {"
    )
    # Apply all four string replacements onto `pre/index.html` after verifying anchors exist.
    assert old_sw in s and old_text in s and old_host in s and old_csp in s, "Expected pre/index.html symbols not found"
    s = s.replace(old_sw, new_sw).replace(old_text, new_text).replace(old_host, new_host).replace(old_csp, new_csp)

    # Recompute the CSP SHA-256 hash of the patched inline <script> so browsers
    # execute the modified loader instead of rejecting it with a CSP violation.
    extractor = _InlineScriptExtractor()
    extractor.feed(s)
    assert extractor.first_script is not None, "Expected inline <script> block not found in pre/index.html"
    # Encode raw SHA-256 digest of inline loader JS and splice into `sha256-...` CSP directive.
    digest = base64.b64encode(hashlib.sha256(extractor.first_script.encode("utf-8")).digest()).decode("ascii")
    s = re.sub(r"sha256-[A-Za-z0-9+/=]+", f"sha256-{digest}", s, count=1)
    idx_path.write_text(s, encoding="utf-8")


if __name__ == "__main__":
    main()
