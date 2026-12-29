"use strict";
// Shows Claude's formatting: headings, lists, tables, code, bold and links.
// Everything is built as elements with plain text, so a message can't inject HTML.
// A mermaid block is marked "diagram" and an equation "math"; app.js draws them.
const markdown = (() => {
  const make = (tag, ...children) => {
    const node = document.createElement(tag);
    node.append(...children);
    return node;
  };

  // An equation keeps its source as its text until app.js draws it, and if it can't be drawn.
  function math(source, tex, display) {
    const node = make(display ? "div" : "span", source);
    node.className = display ? "math display" : "math";
    node.dataset.tex = tex.trim();
    return node;
  }

  // LaTeX is \( … \), \[ … \], $$ … $$ or $ … $. A price such as $5 is not: the text between
  // single dollars may not start or end with a space, and no digit may follow the closing one.
  const INLINE = new RegExp([
    /(`+)(.+?)\1/, /\*\*(.+?)\*\*/, /\[([^\]]+)\]\(([^)\s]+)\)/, /(?<![\w*])\*([^*\s][^*]*)\*(?!\w)/,
    /\\\((.+?)\\\)/, /\\\[(.+?)\\\]/, /\$\$(.+?)\$\$/, /(?<![\w$\\])\$(?![\s$])([^$\n]+?)(?<![\s\\])\$(?![\w$])/,
  ].map((part) => part.source).join("|"));

  function inline(text) {
    const out = [];
    let found;
    while ((found = INLINE.exec(text))) {
      const [all, , code, bold, label, url, italic, round, square, dollars, dollar] = found;
      const tex = round ?? square ?? dollars ?? dollar;
      out.push(text.slice(0, found.index));
      if (code !== undefined) out.push(make("code", code.trim()));
      else if (tex !== undefined) out.push(math(all, tex, square !== undefined || dollars !== undefined));
      else if (bold !== undefined) out.push(make("strong", ...inline(bold)));
      else if (italic !== undefined) out.push(make("em", ...inline(italic)));
      else if (/^https?:\/\//.test(url)) {
        const link = make("a", ...inline(label));
        Object.assign(link, { href: url, target: "_blank", rel: "noreferrer" });
        out.push(link);
      } else out.push(...inline(label));   // a file path: nothing to open here
      text = text.slice(found.index + all.length);
    }
    return [...out, text];
  }

  const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  const FENCE = /^\s*(```|~~~)\s*([\w+#.-]*)/;

  // Colours for code: enough to tell comments, strings, numbers, keywords and brackets apart.
  const HASH = /^(py|python|sh|bash|zsh|shell|console|yaml|yml|toml|ruby|rb|r|perl|make|makefile|dockerfile|ini|conf)$/i;
  const PLAIN = /^(|text|txt|plain|output|log|mermaid|markdown|md)$/i;
  const WORDS = "and|as|async|await|break|case|catch|class|const|continue|def|default|do|done|elif|else|esac|except"
    + "|export|extends|false|False|fi|finally|fn|for|from|func|function|if|impl|import|in|interface|is|lambda|let"
    + "|match|new|None|not|null|or|package|pass|pub|raise|return|select|static|struct|switch|then|throw|true|True"
    + "|try|type|undefined|use|var|void|where|while|with|yield";

  function paint(language, text) {
    if (PLAIN.test(language)) return [text];
    const comment = HASH.test(language) ? "(?<![\\w$])#.*" : /^sql$/i.test(language) ? "--.*" : "\\/\\/.*|\\/\\*[\\s\\S]*?\\*\\/";
    const parts = new RegExp(`(${comment})|("(?:\\\\.|[^"\\\\\\n])*"|'(?:\\\\.|[^'\\\\\\n])*'|\`(?:\\\\.|[^\`\\\\])*\`)`
      + `|(\\b\\d[\\w.]*)|(\\b(?:${WORDS})\\b)|([()[\\]{}])`, "g");
    const out = [];
    let at = 0;
    for (const found of text.matchAll(parts)) {
      out.push(text.slice(at, found.index));
      const piece = make("span", found[0]);
      piece.className = ["", "com", "str", "num", "key", "par"][found.findIndex((group, n) => n && group !== undefined)];
      out.push(piece);
      at = found.index + found[0].length;
    }
    return [...out, text.slice(at)];
  }

  function code(language, text) {
    const copy = make("button", "Copy");
    copy.type = "button";
    copy.onclick = async () => {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Copied";
      setTimeout(() => { copy.textContent = "Copy"; }, 1500);
    };
    const box = make("div", make("div", make("span", language), copy), make("pre", ...paint(language, text)));
    box.className = language === "mermaid" ? "code diagram" : "code";
    return box;
  }
  const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const HEADING = /^(#{1,6})\s+(.*)$/;
  const isTable = (lines, i) => lines[i].includes("|") && /^[\s|:-]*-[\s|:-]*$/.test(lines[i + 1] || "")
    && lines[i + 1].includes("|");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/)
    .map((c) => c.trim().replaceAll("\\|", "|"));
  // An equation set out by itself, over one line or several.
  const MATH = /^\s*(\\\[|\$\$)/;
  const closes = (line, open) => line.trimEnd().endsWith(open === "$$" ? "$$" : "\\]");
  const starts = (lines, i) => !lines[i].trim() || FENCE.test(lines[i]) || HEADING.test(lines[i]) || MATH.test(lines[i])
    || RULE.test(lines[i]) || ITEM.test(lines[i]) || /^\s*>/.test(lines[i]) || isTable(lines, i);

  function list(lines) {
    const first = ITEM.exec(lines[0]);
    const box = make(/\d/.test(first[2]) ? "ol" : "ul");
    if (box.tagName === "OL") box.start = parseInt(first[2], 10);
    let body = [];
    const finish = () => { if (body.length) box.append(make("li", ...blocks(body))); body = []; };
    for (const line of lines) {
      const item = ITEM.exec(line);
      if (item && item[1].length <= first[1].length) { finish(); body.push(item[3]); }
      else body.push(line.replace(/^\s{1,4}/, ""));
    }
    finish();
    return box;
  }

  function blocks(lines) {
    const out = [];
    let i = 0;
    const take = (test) => {
      const from = i;
      while (i < lines.length && test(i)) i++;
      return lines.slice(from, i);
    };
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (FENCE.test(line)) {
        const language = FENCE.exec(line)[2];
        i++;
        const body = take((n) => !FENCE.test(lines[n])).join("\n");
        out.push(/^(latex|tex|math|katex)$/i.test(language) ? math(body, body, true) : code(language, body));
        i++;
      } else if (MATH.test(line)) {
        const open = MATH.exec(line)[1];
        const from = i++;
        // The closing mark may be on the opening line, after the equation.
        if (!(closes(line, open) && line.trim().length > open.length)) {
          take((n) => !closes(lines[n], open));
          i++;
        }
        const source = lines.slice(from, i).map((l) => l.trim()).join("\n");
        out.push(math(source, source.slice(open.length, closes(source, open) ? -2 : undefined), true));
      } else if (HEADING.test(line)) {
        const [, marks, title] = HEADING.exec(line);
        out.push(make(marks.length < 3 ? "h3" : "h4", ...inline(title)));
        i++;
      } else if (RULE.test(line)) {
        out.push(make("hr"));
        i++;
      } else if (isTable(lines, i)) {
        const head = make("tr", ...cells(line).map((c) => make("th", ...inline(c))));
        i += 2;
        const rows = take((n) => lines[n].includes("|"))
          .map((r) => make("tr", ...cells(r).map((c) => make("td", ...inline(c)))));
        const wrap = make("div", make("table", make("thead", head), make("tbody", ...rows)));
        wrap.className = "table";
        out.push(wrap);
      } else if (/^\s*>/.test(line)) {
        out.push(make("blockquote", ...blocks(
          take((n) => /^\s*>/.test(lines[n])).map((l) => l.replace(/^\s*> ?/, "")))));
      } else if (ITEM.test(line)) {
        // Blank lines belong to the list if another item or indented text follows.
        out.push(list(take((n) => ITEM.test(lines[n]) || /^\s{2,}\S/.test(lines[n])
          || (!lines[n].trim() && /^\s{2,}\S|^\s*([-*+]|\d+[.)])\s/.test(lines[n + 1] || "")))));
      } else {
        const from = i++;
        take((n) => !starts(lines, n));
        const parts = lines.slice(from, i).flatMap((l) => [make("br"), ...inline(l)]).slice(1);
        out.push(make("p", ...parts));
      }
    }
    return out;
  }

  return (text) => blocks(text.split("\n"));
})();
