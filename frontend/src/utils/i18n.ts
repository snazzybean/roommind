/// <reference types="vite/client" />
/**
 * Inline texts (written in the code as a Polish + English pair) for any language.
 *
 * Polish and English come from the pair itself. Any other language is a drop-in file
 * `src/locales/extra/<lang>.json` that maps the English text to its translation; missing texts
 * fall back to English. Run `npm run i18n:template` to refresh `_template.json` with every text.
 */
import { uiLanguage } from "./localize";

const modules = import.meta.glob("../locales/extra/*.json", {
  eager: true,
  import: "default",
}) as Record<string, Record<string, string>>;

const extra: Record<string, Record<string, string>> = {};
for (const [path, dict] of Object.entries(modules)) {
  const lang = (path.split("/").pop() ?? "").replace(/\.json$/, "").toLowerCase();
  if (lang && !lang.startsWith("_")) extra[lang] = dict;
}

/** Language codes that have an extra (inline-text) translation file. */
export const extraLanguages = (): string[] => Object.keys(extra);

/** Pick the text for `language` (HA profile language; the UI language when omitted). */
export function tr(language: string | undefined | null, pl: string, en: string): string {
  const l = (language || uiLanguage() || "en").toLowerCase();
  if (l === "pl" || l.startsWith("pl-")) return pl;
  if (l === "en" || l.startsWith("en-")) return en;
  const dict = extra[l] ?? extra[l.split("-")[0]];
  return (dict && dict[en]) || en;
}

/** Same as `tr`, for code without `hass` at hand. */
export const trUi = (pl: string, en: string): string => tr(undefined, pl, en);
