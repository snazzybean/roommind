// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import "./rs-lead-slider";
import { leadStepIndex, maxLeadStepIndex } from "../../utils/preheat-lead-scale";

afterEach(() => document.body.replaceChildren());

async function slider(value: number, cap: number | null) {
  const el = document.createElement("rs-lead-slider");
  el.language = "en";
  el.value = value;
  el.cap = cap;
  const changes: number[] = [];
  el.addEventListener("value-changed", (e) =>
    changes.push((e as CustomEvent<{ value: number }>).detail.value),
  );
  document.body.append(el);
  await el.updateComplete;
  const input = el.shadowRoot!.querySelector("input")!;
  return { el, input, changes };
}

function move(input: HTMLInputElement, index: number) {
  input.value = String(index);
  input.dispatchEvent(new Event("input"));
  input.dispatchEvent(new Event("change"));
}

test("a stored lead past the limit is shown at the limit and not written back", async () => {
  const { el, input, changes } = await slider(120, 50);
  expect(input.value).toBe(String(maxLeadStepIndex(50)));
  expect(el.shadowRoot!.querySelector(".value")!.textContent!.replace(/\u00a0/g, " ")).toBe(
    "2 h (applies 50 min)",
  );
  expect(el.shadowRoot!.querySelector(".raise")).not.toBeNull();
  expect(changes).toEqual([]);
});

test("moving the slider stops at the limit and saves what it allows", async () => {
  const { input, changes } = await slider(120, 50);
  move(input, leadStepIndex(240));
  expect(input.value).toBe(String(maxLeadStepIndex(50)));
  expect(changes).toEqual([50]);
});

test("without a limit the whole range and no note", async () => {
  const { el, input, changes } = await slider(120, null);
  expect(input.value).toBe(String(leadStepIndex(120)));
  expect(el.shadowRoot!.querySelector(".raise")).toBeNull();
  move(input, leadStepIndex(240));
  expect(changes).toEqual([240]);
});
