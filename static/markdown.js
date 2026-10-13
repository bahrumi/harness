// Renderizador de Markdown mínimo e seguro: todo texto passa por esc(); HTML cru do modelo nunca é interpretado.
// Imagens ![alt](url =300x200) passam pelo proxy do servidor (/api/image), nunca direto da internet.
(function (global) {
  const esc = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  const proxied = url => "/api/image?u=" + encodeURIComponent(url);

  function sizeCss(v, prop) {
    v = String(v == null ? "" : v).trim();
    if (/^\d+(\.\d+)?%$/.test(v)) return `${prop}:${Math.min(parseFloat(v), 100)}%`;
    if (/^\d+(px)?$/.test(v)) return `${prop}:${Math.max(16, Math.min(parseInt(v, 10), 1600))}px`;
    return "";
  }
  const imgStyle = (w, h) => [sizeCss(w, "width"), sizeCss(h, "height")].filter(Boolean).join(";");

  function parseAttrs(str) {
    const o = {};
    (str || "").replace(/([a-z]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'}]+))/gi,
      (_, k, a, b, c) => { o[k.toLowerCase()] = a !== undefined ? a : b !== undefined ? b : c; return ""; });
    return o;
  }

  // ![alt](url){width=300 align=right caption="Legenda"}  ou  ![alt](url =300x)
  // align: left/right (o texto contorna), center (bloco centralizado), inline (no fluxo do texto, padrão)
  function imgHtml(alt, url, w, h, attrs = {}) {
    if (!/^https?:\/\//i.test(url)) return esc(alt);
    const width = attrs.width || w, height = attrs.height || h, caption = attrs.caption || "";
    let align = String(attrs.align || "").toLowerCase();
    if (!["left", "right", "center", "inline"].includes(align)) align = caption ? "center" : "";
    const src = `src="${esc(proxied(url))}" alt="${esc(alt)}" loading="lazy" referrerpolicy="no-referrer"`;
    if (!align || align === "inline" && !caption) {
      const st = imgStyle(width, height);
      return `<img class="md-img" ${src}${st ? ` style="${esc(st)}"` : ""}>`;
    }
    // figura: porcentagem vale para a figura (em relação ao balão) e a imagem a preenche
    const pct = /%\s*$/.test(String(width || ""));
    const figSt = pct ? sizeCss(width, "width") : "";
    const imgSt = pct ? ["width:100%", sizeCss(height, "height")].filter(Boolean).join(";") : imgStyle(width, height);
    return `<span class="md-fig ${align}"${figSt ? ` style="${esc(figSt)}"` : ""}><img class="md-img" ${src}${imgSt ? ` style="${esc(imgSt)}"` : ""}>` +
      (caption ? `<span class="md-cap">${esc(caption)}</span>` : "") + "</span>";
  }

  const URL_RE = "((?:[^\\s()]|\\([^\\s()]*\\))+)";   // aceita um nível de parênteses (links da Wikipédia)
  const IMG_RE = new RegExp("!\\[([^\\]]*)\\]\\(\\s*" + URL_RE + "(?:\\s+=(\\d*%?)x(\\d*%?))?\\s*\\)(?:\\{([^}\\n]*)\\})?", "g");
  const LINK_RE = new RegExp("\\[([^\\]]+)\\]\\(\\s*" + URL_RE + '(?:\\s+"[^"]*")?\\s*\\)', "g");

  function inline(s, store) {
    const hold = html => "\u0000" + (store.push(html) - 1) + "\u0000";
    s = s.replace(/`([^`\n]+)`/g, (_, c) => hold("<code>" + esc(c) + "</code>"));
    s = s.replace(IMG_RE, (_, alt, url, w, h, attrs) => hold(imgHtml(alt, url, w, h, parseAttrs(attrs))));
    s = s.replace(LINK_RE, (_, t, url) => /^(https?:\/\/|mailto:)/i.test(url)
      ? hold(`<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${inline(t, store)}</a>`)
      : esc(t));
    s = esc(s);
    s = s.replace(/\*\*([^\n]+?)\*\*/g, "<strong>$1</strong>").replace(/__([^\n]+?)__/g, "<strong>$1</strong>");
    s = s.replace(/(^|[^\w*])\*([^\s*][^*\n]*?)\*(?![\w*])/g, "$1<em>$2</em>");
    s = s.replace(/(^|[^\w_])_([^\s_][^_\n]*?)_(?![\w_])/g, "$1<em>$2</em>");
    s = s.replace(/~~([^\n]+?)~~/g, "<del>$1</del>");
    s = s.replace(/(^|[\s(])(https?:\/\/[^\s<]+?)([.,;:!?)]*)(?=\s|$)/g,
      (_, pre, url, tail) => `${pre}<a href="${url}" target="_blank" rel="noopener noreferrer">${url}</a>${tail}`);
    for (let i = 0; i < 4 && /\u0000\d+\u0000/.test(s); i++) s = s.replace(/\u0000(\d+)\u0000/g, (_, n) => store[+n]);
    return s;
  }

  const LIST_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
  const isBlank = l => !l.trim();
  const splitRow = l => l.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());

  function startsBlock(lines, i) {
    const l = lines[i];
    return /^\u0001\d+\u0001$/.test(l) || /^#{1,6}\s/.test(l) || /^\s*>/.test(l) || LIST_RE.test(l) ||
      /^\s*([-*_])(\s*\1){2,}\s*$/.test(l) || (l.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]));
  }

  function parseBlocks(lines, codeBlocks, store) {
    const inl = t => inline(t, store), out = [];
    let i = 0, m;
    while (i < lines.length) {
      const line = lines[i];
      if (isBlank(line)) { i++; continue; }
      if ((m = line.match(/^\u0001(\d+)\u0001$/))) { out.push(codeBlocks[+m[1]]); i++; continue; }
      if ((m = line.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/))) { out.push(`<h${m[1].length}>${inl(m[2])}</h${m[1].length}>`); i++; continue; }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      if (/^\s*>/.test(line)) {
        const inner = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) inner.push(lines[i++].replace(/^\s*> ?/, ""));
        out.push(`<blockquote>${parseBlocks(inner, codeBlocks, store)}</blockquote>`);
        continue;
      }
      if (line.includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
        const head = splitRow(line), aligns = splitRow(lines[i + 1]).map(c => c.startsWith(":") && c.endsWith(":") ? "center" : c.endsWith(":") ? "right" : "");
        i += 2;
        const cell = (tag, c, k) => `<${tag}${aligns[k] ? ` style="text-align:${aligns[k]}"` : ""}>${inl(c)}</${tag}>`;
        let html = "<table><thead><tr>" + head.map((c, k) => cell("th", c, k)).join("") + "</tr></thead><tbody>";
        while (i < lines.length && !isBlank(lines[i]) && lines[i].includes("|"))
          html += "<tr>" + splitRow(lines[i++]).map((c, k) => cell("td", c, k)).join("") + "</tr>";
        out.push(html + "</tbody></table>");
        continue;
      }
      if (LIST_RE.test(line)) {
        const stack = [], html = [];
        while (i < lines.length) {
          if (isBlank(lines[i]) && i + 1 < lines.length && LIST_RE.test(lines[i + 1])) i++;
          if (!(m = lines[i] && lines[i].match(LIST_RE))) break;
          const indent = m[1].replace(/\t/g, "    ").length, tag = /\d/.test(m[2]) ? "ol" : "ul";
          while (stack.length && indent < stack[stack.length - 1].indent) html.push(`</li></${stack.pop().tag}>`);
          const top = stack[stack.length - 1];
          if (top && indent < top.indent + 2 && top.tag === tag) html.push("</li><li>");
          else {
            if (top && indent < top.indent + 2) html.push(`</li></${stack.pop().tag}>`);   // mudou o tipo da lista no mesmo nível
            const start = tag === "ol" && parseInt(m[2], 10) !== 1 ? ` start="${parseInt(m[2], 10)}"` : "";
            html.push(`<${tag}${start}><li>`);
            stack.push({ indent, tag });
          }
          html.push(inl(m[3]));
          i++;
        }
        while (stack.length) html.push(`</li></${stack.pop().tag}>`);
        out.push(html.join(""));
        continue;
      }
      const para = [];
      while (i < lines.length && !isBlank(lines[i]) && (para.length === 0 || !startsBlock(lines, i))) para.push(lines[i++]);
      out.push("<p>" + inl(para.join("\n")).replace(/\n/g, "<br>") + "</p>");
    }
    return out.join("");
  }

  function mdToHtml(src) {
    src = String(src == null ? "" : src).replace(/[\u0000\u0001]/g, "").replace(/\r\n?/g, "\n");
    const codeBlocks = [], store = [];
    // blocos de código primeiro (um bloco ainda aberto, durante o streaming, também conta)
    src = src.replace(/(^|\n)```([\w+#.-]*)[^\n]*\n([\s\S]*?)(\n```[ \t]*(?=\n|$)|$)/g, (_, pre, lang, code) => {
      codeBlocks.push(`<pre><div class="code-head"><span>${esc(lang)}</span><button type="button" class="copy">Copiar</button></div><code>${esc(code)}</code></pre>`);
      return `${pre}\u0001${codeBlocks.length - 1}\u0001`;
    });
    return parseBlocks(src.split("\n"), codeBlocks, store);
  }

  global.mdToHtml = mdToHtml;
  global.imgStyle = imgStyle;
})(window);
