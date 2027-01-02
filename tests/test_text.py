"""Both languages need the same texts, and the pages must not use one that is missing"""
import shutil, subprocess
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
