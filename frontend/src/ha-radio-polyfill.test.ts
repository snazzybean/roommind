// @vitest-environment happy-dom
import { afterEach, expect, test } from "vitest";
import { HaRadioPolyfill } from "./ha-radio-polyfill";

if (!customElements.get("ha-radio")) customElements.define("ha-radio", HaRadioPolyfill);

afterEach(() => document.body.replaceChildren());

async function labelled(checked = false) {
  const label = document.createElement("label");
  const radio = document.createElement("ha-radio") as HaRadioPolyfill;
  radio.value = "daytime";
  radio.checked = checked;
  label.append(radio, " Daytime (7:00-22:00)");
  document.body.append(label);
  await radio.updateComplete;
  const changes: string[] = [];
  label.addEventListener("change", (e) => changes.push((e.target as HaRadioPolyfill).value));
  return { radio, changes };
}

test("the polyfill can be the control of a surrounding label", () => {
  expect((HaRadioPolyfill as unknown as { formAssociated?: boolean }).formAssociated).toBe(true);
});

test("a click the label hands to the radio selects it", async () => {
  const { radio, changes } = await labelled();
  radio.click();
  expect(radio.checked).toBe(true);
  expect(changes).toEqual(["daytime"]);
});

test("a click on the inner input fires one change, not two", async () => {
  const { radio, changes } = await labelled();
  radio.shadowRoot!.querySelector("input")!.click();
  expect(radio.checked).toBe(true);
  expect(changes).toEqual(["daytime"]);
});

test("a checked or disabled radio ignores the label's click", async () => {
  const checked = await labelled(true);
  checked.radio.click();
  expect(checked.changes).toEqual([]);

  const disabled = await labelled();
  disabled.radio.disabled = true;
  disabled.radio.click();
  expect(disabled.radio.checked).toBe(false);
  expect(disabled.changes).toEqual([]);
});
