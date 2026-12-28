import { Fragment, type ReactNode } from "react";

// What an agent writes, shown the way it was meant: paragraphs, lists, headings, bold, code, tables and links.
//
// It is read into React elements and never into HTML, so nothing an agent copied from a web page can become a
// script or a button here. Two more things, because an agent may have been fooled by what it read:
//   - a picture is shown as a link. Loading it would call an address of someone else's choice, with whatever is in it;
//   - a link whose words are not its address says where it really goes.

const INLINE = /(`[^`\n]+`)|(\*\*(?=\S)(?:.+?)\*\*)|(!?\[[^\]\n]{1,300}\]\(<?https?:\/\/(?:[^\s<>()]|\([^\s<>()]*\))+>?\))|(https?:\/\/[^\s<>"'`]+)|(\*(?=\S)[^*\n]+?\*)/;

function host(url: string): string {
  try {
    return new URL(url).host.replace(/^www\./, "");
  } catch {
    return "";
  }
}

function Out({ href, children }: { href: string; children?: ReactNode }) {
  return <a href={href} target="_blank" rel="noopener noreferrer nofollow">{children ?? href}</a>;
}

function inline(text: string, depth = 0): ReactNode[] {
  const out: ReactNode[] = [];
  let rest = text, key = 0;
  for (let m = INLINE.exec(rest); m; m = INLINE.exec(rest)) {
    out.push(rest.slice(0, m.index));
    let [found] = m;
    if (m[1]) out.push(<code key={key++}>{found.slice(1, -1)}</code>);
    else if (m[2]) out.push(<b key={key++}>{depth < 3 ? inline(found.slice(2, -2), depth + 1) : found.slice(2, -2)}</b>);
    else if (m[3]) {
      const [, words, raw] = /^!?\[([^\]]*)\]\(<?([^\s<>]+)>?\)$/.exec(found)!;
      const at = host(raw);
      if (!at) out.push(found);
      else out.push(<Fragment key={key++}><Out href={raw}>{words}</Out>{!words.includes(at) && <small className="muted"> ({at})</small>}</Fragment>);
    } else if (m[4]) {
      // A full stop or a bracket after an address belongs to the sentence, not to the address.
      let open = 0;
      const extra = [...found].findIndex((c) => (open += c === "(" ? 1 : c === ")" ? -1 : 0) < 0);
      const url = (extra < 0 ? found : found.slice(0, extra)).replace(/[.,;:!?*]+$/, "");
      found = url;
      out.push(host(url) ? <Out key={key++} href={url} /> : url);
    } else out.push(<i key={key++}>{found.slice(1, -1)}</i>);
    rest = rest.slice(m.index + found.length);
  }
  out.push(rest);
  return out;
}

const lines = (text: string[]) => text.map((l, i) => <Fragment key={i}>{i > 0 && <br />}{inline(l)}</Fragment>);
const cells = (row: string) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
const ITEM = /^(\s*)([-*•]|\d{1,3}[.)])\s+(.*)$/;

export function Text({ children }: { children: string }) {
  const out: ReactNode[] = [];
  const all = children.replaceAll("\r\n", "\n").split("\n");
  let i = 0;
  while (i < all.length) {
    const line = all[i], key = i;
    if (/^\s*```/.test(line)) {
      let end = i + 1;
      while (end < all.length && !/^\s*```\s*$/.test(all[end])) end++;
      out.push(<pre key={key}>{all.slice(i + 1, end).join("\n")}</pre>);
      i = end + 1;
    } else if (!line.trim()) i++;
    else if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) {
      out.push(<hr key={key} />);
      i++;
    } else if (/^#{1,6}\s/.test(line)) {
      out.push(<p key={key}><b>{inline(line.replace(/^#+\s+/, ""))}</b></p>);
      i++;
    } else if (line.includes("|") && /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/.test(all[i + 1] ?? "")) {
      let end = i + 2;
      while (end < all.length && all[end].includes("|")) end++;
      const wide = cells(line).length;
      out.push(
        <div key={key} className="table-wrap"><table>
          <thead><tr>{cells(line).map((c, j) => <th key={j}>{inline(c)}</th>)}</tr></thead>
          <tbody>{all.slice(i + 2, end).map((r, j) => <tr key={j}>{cells(r).slice(0, wide).map((c, k) => <td key={k}>{inline(c)}</td>)}</tr>)}</tbody>
        </table></div>,
      );
      i = end;
    } else if (ITEM.test(line)) {
      const numbered = /^\s*\d/.test(line);
      const items: { deep: number; text: string[] }[] = [];
      const first = Number(/\d+/.exec(line)?.[0] ?? 1);
      while (i < all.length && (ITEM.test(all[i]) ? items.length === 0 || /^\s/.test(all[i]) || /^\d/.test(all[i]) === numbered : /^\s+\S/.test(all[i]))) {
        const m = ITEM.exec(all[i]);
        if (m) items.push({ deep: Math.min(3, Math.floor(m[1].replaceAll("\t", "  ").length / 2)), text: [m[3]] });
        else items.at(-1)!.text.push(all[i].trim());
        i++;
        if (!all[i]?.trim() && ITEM.test(all[i + 1] ?? "") && /^\s*\d/.test(all[i + 1]) === numbered) i++; // an empty line between two items
      }
      const list = items.map((it, j) => <li key={j} style={it.deep ? { marginLeft: it.deep * 18, listStyleType: "disc" } : undefined}>{lines(it.text)}</li>);
      out.push(numbered ? <ol key={key} start={first}>{list}</ol> : <ul key={key}>{list}</ul>);
    } else if (/^\s*>\s?/.test(line)) {
      const quote = [];
      while (i < all.length && /^\s*>\s?/.test(all[i])) quote.push(all[i++].replace(/^\s*>\s?/, ""));
      out.push(<blockquote key={key}>{lines(quote)}</blockquote>);
    } else {
      const para = [line];
      while (++i < all.length && all[i].trim() && !ITEM.test(all[i]) && !/^\s*(```|#{1,6}\s|>)/.test(all[i]) && !(all[i].includes("|") && /^[\s|:-]*-[\s|:-]*$/.test(all[i + 1] ?? ""))) para.push(all[i]);
      out.push(<p key={key}>{lines(para)}</p>);
    }
  }
  return <div className="text">{out}</div>;
}
