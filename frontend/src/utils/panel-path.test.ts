import { describe, expect, it } from "vitest";
import { panelBase, panelBaseFromHass, panelUrl } from "./panel-path";

describe("panelBase / panelUrl", () => {
  it("takes the first path segment as the panel base", () => {
    expect(panelBase("/roommind_hybrid/settings/hybrid")).toBe("/roommind_hybrid");
    expect(panelBase("/roommind")).toBe("/roommind");
    expect(panelUrl("/settings/mold", "/roommind_hybrid/areas")).toBe(
      "/roommind_hybrid/settings/mold",
    );
  });

  it("falls back to /roommind outside a panel path", () => {
    expect(panelBase("/")).toBe("/roommind");
  });
});

describe("panelBaseFromHass", () => {
  it("finds the RoomMind panel by its element name", () => {
    const hass = {
      panels: {
        lovelace: { url_path: "lovelace", config: null },
        roommind_hybrid: {
          url_path: "roommind_hybrid",
          config: { _panel_custom: { name: "roommind-panel" } },
        },
      },
    };
    expect(panelBaseFromHass(hass)).toBe("/roommind_hybrid");
    expect(panelBaseFromHass({})).toBe("/roommind");
  });
});
