// Roda com: node --test tests/
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const sandbox = {};
sandbox.window = sandbox;
vm.runInNewContext(readFileSync(new URL("../static/markdown.js", import.meta.url), "utf8"), sandbox);
const md = sandbox.mdToHtml;

test("formatação básica", () => {
  assert.equal(md("**a** *b* `c`"), "<p><strong>a</strong> <em>b</em> <code>c</code></p>");
  assert.match(md("# T"), /^<h1>T<\/h1>$/);
});

test("lista aninhada, tabela e código", () => {
  assert.equal(md("1. a\n   - b\n2. c"), "<ol><li>a<ul><li>b</li></ul></li><li>c</li></ol>");
  assert.match(md("| a | b |\n|---|:-:|\n| 1 | 2 |"), /<table><thead><tr><th>a<\/th><th style="text-align:center">b<\/th>/);
  assert.match(md("```js\nlet a = 1 < 2;\n```"), /<code>let a = 1 &lt; 2;<\/code>/);
  assert.match(md("```js\nainda aberto"), /<code>ainda aberto<\/code>/);   // streaming
});

test("imagens vão pelo proxy e aceitam tamanho", () => {
  const h = md("![gato](https://x.org/g.png =300x)");
  assert.match(h, /src="\/api\/image\?u=https%3A%2F%2Fx\.org%2Fg\.png"/);
  assert.match(h, /style="width:300px"/);
  assert.match(md("![x](https://x.org/g.png =9999x)"), /width:1600px/);   // limitado
  assert.equal(md("![x](javascript:alert(1))"), "<p>x</p>");              // esquema não permitido vira só o texto
});

test("imagem inline com alinhamento, tamanho e legenda", () => {
  const right = md('Texto ![gato](https://x.org/g.png){width=200 align=right} segue');
  assert.match(right, /<span class="md-fig right"><img class="md-img" src="[^"]+" alt="gato"[^>]*style="width:200px"><\/span>/);
  assert.match(right, /^<p>Texto <span/);                                     // dentro do parágrafo: o texto contorna
  const cap = md('![a](https://x.org/a.png){width=50% caption="Uma <b>legenda</b>"}');
  assert.match(cap, /<span class="md-fig center" style="width:50%"><img [^>]*style="width:100%"><span class="md-cap">Uma &lt;b&gt;legenda&lt;\/b&gt;<\/span>/);
  assert.match(md("![a](https://x.org/a.png){align=inline}"), /^<p><img class="md-img"/);   // inline sem legenda = <img> comum
  assert.match(md("![a](https://x.org/a.png){align=bogus width=999999}"), /width:1600px/);   // align inválido ignorado, tamanho limitado
  assert.doesNotMatch(md('![a](https://x.org/a.png){caption="x" onerror="alert(1)"}'), /onerror/);
});

test("HTML e URLs perigosas não viram elementos ou atributos", () => {
  const attacks = [
    "<img src=x onerror=alert(1)>", "<script>alert(1)</script>", "[x](javascript:alert(1))",
    '[x](https://a.com" onmouseover="alert(1))', '![a" onerror="alert(1)](https://a.com/x.png)',
    "`<img src=x onerror=alert(1)>`", "```\n</code></pre><img src=x onerror=alert(1)>\n```",
    "| <img src=x onerror=alert(1)> |\n|---|\n| x |", "# <img src=x onerror=alert(1)>",
    "<a href='javascript:alert(1)'>x</a>", "\u00000\u0000 \u00010\u0001",
  ];
  for (const a of attacks) {
    const h = md(a);
    const bare = h.replace(/"[^"]*"/g, '""');   // valores de atributo entre aspas são inertes (já escapados)
    assert.doesNotMatch(bare, /<(img|a)[^>]*\son\w+=|<script/i, a);
    assert.doesNotMatch(h, /(href|src)="\s*javascript:/i, a);
    assert.doesNotMatch(h, /<img src=x/i, a);
  }
});
