import { describe, expect, it } from "vitest";
import { tr } from "./i18n";
import { localize, availableLanguages } from "./localize";
import en from "../locales/en.json";
import pl from "../locales/pl.json";

describe("tr (inline Polish/English texts)", () => {
  it("returns the Polish text for Polish", () => {
    expect(tr("pl", "Kocioł", "Boiler")).toBe("Kocioł");
    expect(tr("pl-PL", "Kocioł", "Boiler")).toBe("Kocioł");
  });
  it("returns the English text for English and unknown languages", () => {
    expect(tr("en", "Kocioł", "Boiler")).toBe("Boiler");
    expect(tr("xx", "Kocioł", "Boiler")).toBe("Boiler");
  });
});

describe("panel locales", () => {
  it("are picked up from the locales folder, Polish included", () => {
    expect(availableLanguages()).toEqual(expect.arrayContaining(["en", "pl", "de"]));
    expect(localize("panel.tab.rooms", "pl")).toBe("Pomieszczenia");
    expect(localize("panel.tab.rooms", "pl-PL")).toBe("Pomieszczenia");
  });
  it("Polish has every English key with the same placeholders", () => {
    const ph = (v: string) => (v.match(/\{\w+\}/g) ?? []).sort().join(",");
    for (const [k, v] of Object.entries(en)) {
      expect(pl, k).toHaveProperty(k);
      expect(ph((pl as Record<string, string>)[k]), k).toBe(ph(v));
    }
  });
});
