// @vitest-environment happy-dom
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import "./roommind-panel";
import type { HomeAssistant } from "./types";

const reload = vi.fn();

beforeEach(() => {
  vi.spyOn(window.location, "reload").mockImplementation(reload);
});

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
  reload.mockClear();
});

/** The opened panel; every request for the rooms is recorded. */
function openPanel() {
  const callWS = vi.fn(async () => ({ rooms: {} }));
  const el = document.createElement("roommind-panel");
  Object.assign(el, {
    hass: {
      language: "en",
      states: {},
      areas: {},
      entities: {},
      devices: {},
      config: { unit_system: { temperature: "°C" } },
      locale: {},
      callWS,
    } as unknown as HomeAssistant,
    route: { prefix: "/roommind", path: "" },
  });
  document.body.append(el);
  callWS.mockClear();
  return { el, callWS };
}

function returnToTab() {
  expect(document.hidden).toBe(false);
  document.dispatchEvent(new Event("visibilitychange"));
}

test("returning to the tab refreshes the rooms of the open panel", () => {
  const { callWS } = openPanel();
  returnToTab();
  expect(callWS).toHaveBeenCalledExactlyOnceWith({ type: "roommind/rooms/list" });
  expect(reload).not.toHaveBeenCalled();
});

test("returning to the tab does nothing once the panel was left", () => {
  const { el, callWS } = openPanel();
  el.remove();
  returnToTab();
  expect(callWS).not.toHaveBeenCalled();
  expect(reload).not.toHaveBeenCalled();
});

test("a panel put back into the page refreshes once", () => {
  const { el, callWS } = openPanel();
  el.remove();
  document.body.append(el);
  callWS.mockClear();
  returnToTab();
  expect(callWS).toHaveBeenCalledOnce();
});
