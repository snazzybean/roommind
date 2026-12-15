/// <reference types="vite/client" />
import en from "../locales/en.json";

export type TranslationKey = keyof typeof en;

/**
 * Every `src/locales/<lang>.json` is picked up automatically: adding a language is adding one
 * file (copy en.json, translate the values). Keys missing in it fall back to English.
 */
const modules = import.meta.glob("../locales/*.json", { eager: true, import: "default" }) as Record<
  string,
  Record<string, string>
>;
const translations: Record<string, Record<string, string>> = { en };
for (const [path, dict] of Object.entries(modules)) {
  const lang = (path.split("/").pop() ?? "").replace(/\.json$/, "").toLowerCase();
  if (lang) translations[lang] = dict;
}

/** Language codes with a translation file. */
export const availableLanguages = (): string[] => Object.keys(translations);

/**
 * HA profile language once the frontend is connected, else the browser language. For
 * components without `hass` (shared leaf elements, the card picker entry).
 */
export function uiLanguage(): string {
  const root = document.querySelector("home-assistant") as { hass?: { language?: string } } | null;
  return root?.hass?.language ?? navigator.language ?? "en";
}

/**
 * Look up a translation key for the given language.
 * Falls back to English if the key is missing in the target language.
 * Supports simple {placeholder} interpolation.
 */
export function localize(
  key: TranslationKey,
  language: string,
  params?: Record<string, string | number>,
): string {
  const code = (language || "en").toLowerCase();
  const lang = translations[code] ?? translations[code.split("-")[0]] ?? translations.en;
  let result = lang[key] ?? translations.en[key] ?? key;

  if (params) {
    for (const [k, v] of Object.entries(params)) {
      result = result.replaceAll(`{${k}}`, String(v));
    }
  }

  return result;
}
