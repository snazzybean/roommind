// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";
import type { HomeAssistant } from "../../types";
import "./rs-settings-compressor";
import type { RsSettingsCompressor } from "./rs-settings-compressor";
import "./rs-settings-learning";
import type { RsSettingsLearning } from "./rs-settings-learning";
import "./rs-settings-orphans";
import type { RsSettingsOrphans } from "./rs-settings-orphans";
import "./rs-settings-reset";
import type { RsSettingsReset } from "./rs-settings-reset";

function makeHass(): HomeAssistant {
  return {
    states: {
      "climate.living": {
        entity_id: "climate.living",
        state: "heat",
        attributes: { friendly_name: "Living TRV", hvac_modes: ["off", "heat"] },
      },
      "switch.boiler": {
        entity_id: "switch.boiler",
        state: "off",
        attributes: { friendly_name: "Main Boiler" },
      },
    },
    areas: {
      living: { area_id: "living", name: "Living Room" },
    },
    entities: {},
    devices: {},
    config: { unit_system: { temperature: "°C" } },
    language: "en",
    callWS: async () => ({}),
    callService: async () => {},
  } as unknown as HomeAssistant;
}

function matchingFixedTrapRules(el: Element): string[] {
  const traps: string[] = [];
  const FIXED_TRAP_PROP =
    /(?:^|[;{]\s*)(container-type|container|contain|transform|filter|backdrop-filter|perspective|will-change)\s*:\s*([^;}]+)/gi;

  const checkCssText = (cssText: string, asHost: boolean) => {
    const clean = cssText.replace(/\/\*[\s\S]*?\*\//g, "");
    const blockRe = /([^{}]+)\{([^{}]*)\}/g;
    let block: RegExpExecArray | null;
    while ((block = blockRe.exec(clean)) !== null) {
      const rawSelector = block[1].trim();
      if (
        !rawSelector ||
        rawSelector.startsWith("@") ||
        rawSelector === "from" ||
        rawSelector === "to"
      ) {
        continue;
      }
      const body = block[2];
      for (const sel of rawSelector.split(",").map((s) => s.trim())) {
        let matched = false;
        if (asHost && sel.startsWith(":host")) {
          const rest = sel.slice(":host".length).trim();
          if (!rest) matched = true;
          else if (rest.startsWith("(") && rest.endsWith(")")) {
            try {
              matched = el.matches(rest.slice(1, -1));
            } catch {
              matched = false;
            }
          }
        } else if (!asHost && !sel.startsWith(":host")) {
          try {
            matched = el.matches(sel);
          } catch {
            matched = false;
          }
        }
        if (!matched) continue;
        FIXED_TRAP_PROP.lastIndex = 0;
        let prop: RegExpExecArray | null;
        while ((prop = FIXED_TRAP_PROP.exec(body)) !== null) {
          const name = prop[1].toLowerCase();
          const val = prop[2].trim().toLowerCase();
          if (val !== "none" && val !== "normal" && val !== "initial" && val !== "unset") {
            traps.push(`${el.tagName.toLowerCase()} { ${name}: ${val} } (${sel})`);
          }
        }
      }
    }
  };

  if ((el as HTMLElement).shadowRoot) {
    const ctor = el.constructor as { elementStyles?: Array<{ cssText?: string }> };
    for (const s of ctor.elementStyles ?? []) {
      if (s?.cssText) checkCssText(s.cssText, true);
    }
  }
  const root = el.getRootNode();
  if (root instanceof ShadowRoot && root.host) {
    const hostCtor = root.host.constructor as { elementStyles?: Array<{ cssText?: string }> };
    for (const s of hostCtor.elementStyles ?? []) {
      if (s?.cssText) checkCssText(s.cssText, false);
    }
  }
  return traps;
}

function ancestorFixedTraps(backdrop: Element): string[] {
  const traps: string[] = [];
  let cur: Element | null =
    backdrop.parentElement ??
    (backdrop.getRootNode() instanceof ShadowRoot
      ? (backdrop.getRootNode() as ShadowRoot).host
      : null);
  while (cur && cur !== document.body && cur !== document.documentElement) {
    traps.push(...matchingFixedTrapRules(cur));
    cur =
      cur.parentElement ??
      (cur.getRootNode() instanceof ShadowRoot ? (cur.getRootNode() as ShadowRoot).host : null);
  }
  return traps;
}

describe("settings modal dialog viewport parenting (#739)", () => {
  it("opens the compressor group editor dialog anchored to the window, not trapped by settings containment", async () => {
    const el = document.createElement("rs-settings-compressor") as RsSettingsCompressor;
    el.hass = makeHass();
    el.rooms = {};
    el.sharedDevices = [];
    el.compressorGroups = [];
    document.body.appendChild(el);
    await el.updateComplete;

    el.addEventListener("setting-changed", ((
      e: CustomEvent<{ key: string; value: RsSettingsCompressor["compressorGroups"] }>,
    ) => {
      if (e.detail.key === "compressorGroups") {
        el.compressorGroups = e.detail.value;
      }
    }) as EventListener);

    const addRow = el.shadowRoot!.querySelector("rs-list-row")!;
    addRow.dispatchEvent(new CustomEvent("row-click", { bubbles: true, composed: true }));
    await el.updateComplete;

    const chooserDialog = el.shadowRoot!.querySelector("rs-edit-dialog")!;
    expect(chooserDialog).toBeTruthy();
    await chooserDialog.updateComplete;
    expect(ancestorFixedTraps(chooserDialog.shadowRoot!.querySelector(".backdrop")!)).toEqual([]);

    const choiceRows = chooserDialog.querySelectorAll("rs-list-row");
    expect(choiceRows.length).toBe(2);
    choiceRows[1].dispatchEvent(new CustomEvent("row-click", { bubbles: true, composed: true }));
    await el.updateComplete;

    const editorDialog = el.shadowRoot!.querySelector("rs-edit-dialog")!;
    expect(editorDialog).toBeTruthy();
    await editorDialog.updateComplete;
    expect(ancestorFixedTraps(editorDialog.shadowRoot!.querySelector(".backdrop")!)).toEqual([]);

    el.remove();
  });

  it("keeps confirmation dialogs in learning, orphans, and reset settings anchored to the window", async () => {
    const hass = makeHass();

    const learning = document.createElement("rs-settings-learning") as RsSettingsLearning;
    learning.hass = hass;
    learning.rooms = {};
    document.body.appendChild(learning);
    await learning.updateComplete;
    const learnConfirm = learning.shadowRoot!.querySelector("rs-confirm-dialog")!;
    learnConfirm.open = true;
    await learnConfirm.updateComplete;
    const learnEdit = learnConfirm.shadowRoot!.querySelector("rs-edit-dialog")!;
    await learnEdit.updateComplete;
    expect(ancestorFixedTraps(learnEdit.shadowRoot!.querySelector(".backdrop")!)).toEqual([]);
    learning.remove();

    const orphans = document.createElement("rs-settings-orphans") as RsSettingsOrphans;
    orphans.hass = hass;
    orphans.rooms = [{ area_id: "old_room", display_name: "Old Room" }];
    document.body.appendChild(orphans);
    await orphans.updateComplete;
    const orphanBtn = orphans.shadowRoot!.querySelector("rs-confirm-button")!;
    await orphanBtn.updateComplete;
    orphanBtn.shadowRoot!.querySelector("button")!.click();
    await orphanBtn.updateComplete;
    const orphanConfirm = orphanBtn.shadowRoot!.querySelector("rs-confirm-dialog")!;
    await orphanConfirm.updateComplete;
    const orphanEdit = orphanConfirm.shadowRoot!.querySelector("rs-edit-dialog")!;
    await orphanEdit.updateComplete;
    expect(ancestorFixedTraps(orphanEdit.shadowRoot!.querySelector(".backdrop")!)).toEqual([]);
    orphans.remove();

    const reset = document.createElement("rs-settings-reset") as RsSettingsReset;
    reset.hass = hass;
    reset.rooms = {};
    document.body.appendChild(reset);
    await reset.updateComplete;
    const resetBtn = reset.shadowRoot!.querySelector("rs-confirm-button")!;
    await resetBtn.updateComplete;
    resetBtn.shadowRoot!.querySelector("button")!.click();
    await resetBtn.updateComplete;
    const resetConfirm = resetBtn.shadowRoot!.querySelector("rs-confirm-dialog")!;
    await resetConfirm.updateComplete;
    const resetEdit = resetConfirm.shadowRoot!.querySelector("rs-edit-dialog")!;
    await resetEdit.updateComplete;
    expect(ancestorFixedTraps(resetEdit.shadowRoot!.querySelector(".backdrop")!)).toEqual([]);
    reset.remove();
  });
});
