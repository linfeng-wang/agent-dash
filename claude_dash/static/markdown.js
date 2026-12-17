"use strict";
// Shows Claude's formatting: headings, lists, tables, code, bold and links.
// Everything is built as elements with plain text, so a message can't inject HTML.
const markdown = (() => {
  const make = (tag, ...children) => {
    const node = document.createElement(tag);
    node.append(...children);
    return node;
  };

  const INLINE = /(`+)(.+?)\1|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)|(?<![\w*])\*([^*\s][^*]*)\*(?!\w)/;

  function inline(text) {
    const out = [];
    let found;
    while ((found = INLINE.exec(text))) {
      const [all, , code, bold, label, url, italic] = found;
      out.push(text.slice(0, found.index));
      if (code !== undefined) out.push(make("code", code.trim()));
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
  const FENCE = /^\s*(```|~~~)/;
  const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
  const HEADING = /^(#{1,6})\s+(.*)$/;
  const isTable = (lines, i) => lines[i].includes("|") && /^[\s|:-]*-[\s|:-]*$/.test(lines[i + 1] || "")
    && lines[i + 1].includes("|");
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/)
    .map((c) => c.trim().replaceAll("\\|", "|"));
  const starts = (lines, i) => !lines[i].trim() || FENCE.test(lines[i]) || HEADING.test(lines[i])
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
        i++;
        out.push(make("pre", take((n) => !FENCE.test(lines[n])).join("\n")));
        i++;
      } else if (HEADING.test(line)) {
        out.push(make("h4", ...inline(HEADING.exec(line)[2])));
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
