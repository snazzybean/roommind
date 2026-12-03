import { html } from "lit";
import type { HomeAssistant } from "../../types";

/** Fan quiet hours: "HH:MM" on a 24 h clock, as the backend takes them. */
export const QUIET_TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

/** The room's fans that have quiet hours, each apart. */
export type QuietDevice = "ventilation" | "room_fan";

/** One fan's quiet hours in a room: switched on, own times instead of the general ones, the own times. */
export interface QuietConfig {
  enabled: boolean;
  custom: boolean;
  /** "HH:MM" or "" (not set); kept while unused. */
  start: string;
  end: string;
}

export const QUIET_OFF: QuietConfig = { enabled: false, custom: false, start: "", end: "" };

/** Both times filled in and apart: quiet hours that hold at some time. */
export function quietWindow(start: string, end: string): boolean {
  return QUIET_TIME.test(start) && QUIET_TIME.test(end) && start !== end;
}

/**
 * A time field for fan quiet hours. Home Assistant's own time field shows the time in HA's
 * format; a plain time field is the fallback for releases that do not define ha-selector in the
 * panel. Only a full "HH:MM" different from `value` reaches `onChange`; a cleared field keeps the
 * stored time, unless the field is `clearable`: then clearing it reaches `onChange` as "".
 */
export function quietTimeField(opts: {
  hass: HomeAssistant;
  label: string;
  value: string;
  clearable?: boolean;
  onChange: (time: string) => void;
}) {
  const { hass, label, value, clearable = false, onChange } = opts;
  const fire = (raw: string | undefined) => {
    const time = (raw ?? "").slice(0, 5);
    if (QUIET_TIME.test(time) && time !== value) onChange(time);
    else if (clearable && time === "" && value !== "") onChange("");
  };
  if (customElements.get("ha-selector")) {
    return html`<ha-selector
      .hass=${hass}
      .selector=${{ time: { no_second: true } }}
      .label=${label}
      .required=${!clearable}
      .value=${value || undefined}
      @value-changed=${(e: CustomEvent<{ value?: string }>) => {
        e.stopPropagation();
        fire(e.detail.value);
      }}
    ></ha-selector>`;
  }
  return html`<ha-textfield
    type="time"
    .label=${label}
    .value=${value}
    @change=${(e: Event) => fire((e.target as HTMLInputElement).value)}
  ></ha-textfield>`;
}
