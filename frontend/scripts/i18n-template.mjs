// Collects every inline Polish/English text pair in src/ into src/locales/extra/_template.json.
// A translator copies the template to src/locales/extra/<lang>.json (e.g. de.json) and replaces
// each value (English) with the translation. Keys stay English. Missing keys fall back to English.
//   npm run i18n:template          refresh the template
//   npm run i18n:template -- de    also add new keys to extra/de.json (keeps existing ones)
import { readFileSync, writeFileSync, readdirSync, statSync, existsSync } from "node:fs";
import { join } from "node:path";

const SRC = new URL("../src/", import.meta.url).pathname;
const OUT = join(SRC, "locales/extra");
const STR = String.raw`"((?:[^"\\\n]|\\.)*)"`;
const SEP = String.raw`\s*,\s*`;
const patterns = [
  // _t("pl", "en"), t("pl", "en"), trUi("pl", "en")
  new RegExp(String.raw`\b(?:_t|t|trUi)\(\s*${STR}${SEP}${STR}\s*[,)]`, "g"),
  // tr(lang, "pl", "en")
  new RegExp(String.raw`\btr\(\s*[\w.?]+${SEP}${STR}${SEP}${STR}\s*\)`, "g"),
  // { pl: "…", en: "…" } and labelPl/labelEn, descPl/descEn
  new RegExp(String.raw`\b(?:pl|labelPl|descPl)\s*:\s*${STR}${SEP}(?:en|labelEn|descEn)\s*:\s*${STR}`, "g"),
  // ["pl", "en"] tuples in label maps
  new RegExp(String.raw`\[\s*${STR}${SEP}${STR}\s*\]`, "g"),
];

function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (p.endsWith(".ts") && !p.endsWith(".test.ts")) out.push(p);
  }
  return out;
}

const unescape = (s) => JSON.parse(`"${s}"`);
const found = new Map();
for (const file of walk(SRC)) {
  const code = readFileSync(file, "utf8");
  for (const re of patterns) {
    for (const m of code.matchAll(re)) {
      const [pl, en] = [unescape(m[1]), unescape(m[2])];
      // tuples also match plain string arrays: keep only pairs that differ and look like text
      if (!en || pl === en || !/[a-zA-Z]/.test(en)) continue;
      if (!found.has(en)) found.set(en, pl);
    }
  }
}
const keys = [...found.keys()].sort((a, b) => a.localeCompare(b));
const template = Object.fromEntries(keys.map((k) => [k, k]));
writeFileSync(join(OUT, "_template.json"), JSON.stringify(template, null, 2) + "\n");
console.log(`i18n: ${keys.length} inline texts → locales/extra/_template.json`);

for (const lang of process.argv.slice(2)) {
  const file = join(OUT, `${lang}.json`);
  const current = existsSync(file) ? JSON.parse(readFileSync(file, "utf8")) : {};
  let added = 0;
  for (const k of keys) if (!(k in current)) (current[k] = k), added++;
  writeFileSync(file, JSON.stringify(current, null, 2) + "\n");
  console.log(`i18n: ${lang}.json +${added} new texts to translate`);
}
