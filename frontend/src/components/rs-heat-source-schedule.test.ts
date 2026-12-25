// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import { RsHeatSourceSchedule } from "./rs-heat-source-schedule";
import type { HomeAssistant } from "../types";

afterEach(() => document.body.replaceChildren());

function hass(): HomeAssistant {
  return {
    language: "en",
    states: {},
    user: { is_admin: true },
  } as unknown as HomeAssistant;
}

test("empty view opens the assignment dialog with edit-click", async () => {
  const el = new RsHeatSourceSchedule();
  el.hass = hass();
  el.editing = false;
  el.schedules = [];
  const events: CustomEvent[] = [];
  el.addEventListener("edit-click", (event) => events.push(event as CustomEvent));
  document.body.append(el);
  await el.updateComplete;

  const row = el.shadowRoot!.querySelector("rs-list-row")!;
  row.dispatchEvent(new Event("row-click", { bubbles: true }));
  expect(events).toHaveLength(1);
  expect(events[0].bubbles).toBe(true);
  expect(events[0].composed).toBe(true);
});

test("an assigned schedule opens assignment in view mode and the editor in edit mode", async () => {
  const el = new RsHeatSourceSchedule();
  el.hass = hass();
  el.schedules = [{ entity_id: "schedule.sources" }];
  const editEvents: CustomEvent[] = [];
  const openEvents: CustomEvent[] = [];
  el.addEventListener("edit-click", (event) => editEvents.push(event as CustomEvent));
  el.addEventListener("open-schedule-editor", (event) => openEvents.push(event as CustomEvent));
  document.body.append(el);
  await el.updateComplete;

  el.shadowRoot!.querySelector("rs-list-row")!.dispatchEvent(
    new Event("row-click", { bubbles: true }),
  );
  expect(editEvents).toHaveLength(1);
  expect(openEvents).toHaveLength(0);

  el.editing = true;
  await el.updateComplete;
  el.shadowRoot!.querySelector("rs-list-row")!.dispatchEvent(
    new Event("row-click", { bubbles: true }),
  );
  expect(openEvents).toHaveLength(1);
  expect((openEvents[0].detail as { entityId: string; kind: string }).entityId).toBe(
    "schedule.sources",
  );
  expect((openEvents[0].detail as { entityId: string; kind: string }).kind).toBe("heat_source");
});
