import { describe, expect, test, vi } from "vitest";
import type { HomeAssistant } from "../types";
import { itemFromChanges, subscribeScheduleItem, type ScheduleChange } from "./schedule-api";

const item = (id: string, name = "n") => ({ id, name });

describe("itemFromChanges", () => {
  test("ignores other items", () => {
    expect(itemFromChanges([{ change_type: "added", item: item("b") }], "a")).toBeUndefined();
  });

  test("takes the last change of the item", () => {
    const changes: ScheduleChange[] = [
      { change_type: "added", item: item("a", "old") },
      { change_type: "updated", item: item("a", "new") },
    ];
    expect(itemFromChanges(changes, "a")).toEqual({ item: item("a", "new") });
  });

  test("a removal gives null", () => {
    expect(itemFromChanges([{ change_type: "removed", item: item("a") }], "a")).toEqual({
      item: null,
    });
  });
});

describe("subscribeScheduleItem", () => {
  test("rejects without a connection, so the editor falls back", async () => {
    await expect(subscribeScheduleItem({} as HomeAssistant, "a", vi.fn())).rejects.toThrow();
  });

  test("passes only changes of the item on", async () => {
    let send: (c: ScheduleChange[]) => void = () => undefined;
    const unsub = vi.fn();
    const hass = {
      connection: {
        subscribeMessage: vi.fn(async (cb: typeof send) => {
          send = cb;
          return unsub;
        }),
      },
    } as unknown as HomeAssistant;
    const onItem = vi.fn();
    const stop = await subscribeScheduleItem(hass, "a", onItem);
    send([{ change_type: "updated", item: item("b") }]);
    send([{ change_type: "updated", item: item("a") }]);
    expect(onItem).toHaveBeenCalledTimes(1);
    stop();
    expect(unsub).toHaveBeenCalled();
  });
});
