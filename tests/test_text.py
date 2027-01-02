"""Both languages need the same texts, and the pages must not use one that is missing"""
import re, shutil, subprocess
from pathlib import Path
import pytest
WEB = Path(__file__).parents[1]/"web"
SCRIPT = """
const {TEXTS} = await import(process.argv[1] + "/text.js"); const fs = await import("node:fs");
const flat = (o, p = "") => Object.entries(o).flatMap(([k, v]) => v && typeof v === "object" && !Array.isArray(v) ? flat(v, p + k + ".") : [p + k + ":" + typeof v + (v.length && typeof v !== "string" ? v.length : "")]);
const [a, b] = Object.values(TEXTS).map(t => flat(t).sort().join()); if (a !== b) throw new Error("the languages differ");
const code = ["app", "base", "pages", "link"].map(f => fs.readFileSync(`${process.argv[1]}/${f}.js`, "utf8")).join("");
for (const [, k] of code.matchAll(/\\bT\\.(\\w+)/g)) if (!(k in TEXTS.en)) throw new Error("missing: " + k);
for (const [, k] of fs.readFileSync(`${process.argv[1]}/link.js`, "utf8").matchAll(/\\bL\\.(\\w+)/g)) if (!(k in TEXTS.en.link)) throw new Error("missing: link." + k);
"""
@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_texts():
  subprocess.run(["node", "--input-type=module", "-e", SCRIPT, str(WEB)], check=True)

def names(text):
  """Of each object in a script, skipping strings"""
  stack, out, i = [], [], 0
  word = re.compile(r"([A-Za-z_]\w*|\d+)\s*:(?!:)")
  while i < len(text):
    c = text[i]
    if c in "\"'`":
      i += 1
      while i < len(text) and text[i] != c: i += 2 if text[i] == "\\" else 1
    elif text.startswith("//", i): i = text.find("\n", i)
    elif c in "{[(": stack.append([c, []])
    elif c in "}])": out.append(stack.pop()[1])
    elif stack and stack[-1][0] == "{" and text[:i].rstrip()[-1:] in ("{", ",") and (m := word.match(text, i)): stack[-1][1].append(m[1]); i = m.end() - 1
    i += 1
  return out

def test_no_name_twice():
  found = names((WEB/"text.js").read_text()); assert max(map(len, found)) > 90
  assert [n for ns in found for n in set(ns) if ns.count(n) > 1] == []
  assert names("{a: 1, b: {a: 2}, a: 3}")[-1] == ["a", "b", "a"]
