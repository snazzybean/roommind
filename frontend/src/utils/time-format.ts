/**
 * Clock times in the format the user picked in the Home Assistant profile ("Time format":
 * language, system, 12 or 24 hours). Every displayed time of day goes through here, panel
 * and dashboard card alike.
 */
import type { HomeAssistant } from "../types";

/** What a clock time needs: the language, `hass.locale.time_format` and the zone to show it in. */
export interface TimeLocale {
  language: string;
  time_format?: string;
  /** IANA zone, undefined = the browser's own (see `displayTimeZone`). */
  time_zone?: string;
}

/** Home Assistant's time zone when the browser knows it, else undefined (the browser's own). */
export function haTimeZone(
  hass: Partial<Pick<HomeAssistant, "config">> | undefined,
): string | undefined {
  const zone = hass?.config?.time_zone;
  if (!zone) return undefined;
  try {
    new Intl.DateTimeFormat("en-US", { timeZone: zone });
    return zone;
  } catch {
    return undefined;
  }
}

/**
 * The zone times are shown in, decided like Home Assistant's frontend (`resolveTimeZone`):
 * profile "Time zone" "server" is HA's zone, anything else (default "local") the browser's.
 * Only for display. Day boundaries and schedule helpers stay in `haTimeZone`.
 */
export function displayTimeZone(
  hass: (Pick<HomeAssistant, "locale"> & Partial<Pick<HomeAssistant, "config">>) | undefined,
): string | undefined {
  return hass?.locale?.time_zone === "server" ? haTimeZone(hass) : undefined;
}

/** `language` for components that get their language separately from `hass`. */
export function timeLocale(
  hass:
    | (Pick<HomeAssistant, "language" | "locale"> & Partial<Pick<HomeAssistant, "config">>)
    | undefined,
  language = hass?.language ?? "en",
): TimeLocale {
  return { language, time_format: hass?.locale?.time_format, time_zone: displayTimeZone(hass) };
}

const amPmCache = new Map<string, boolean>();

/**
 * AM/PM or 24 hours, decided like Home Assistant's frontend (`useAmPm`): "12"/"24" are fixed,
 * "system" asks the browser's default locale, "language" the language. Unlike HA, a missing
 * value (no `hass.locale`) also follows the language, as RoomMind did before.
 */
export function useAmPm(locale: TimeLocale): boolean {
  if (locale.time_format === "12") return true;
  if (locale.time_format === "24") return false;
  const probe = locale.time_format === "system" ? undefined : locale.language;
  const key = probe ?? "";
  let amPm = amPmCache.get(key);
  if (amPm === undefined) {
    const evening = new Date(2023, 0, 1, 22);
    try {
      amPm = evening.toLocaleString(probe).includes("10");
    } catch {
      amPm = evening.toLocaleString().includes("10");
    }
    amPmCache.set(key, amPm);
  }
  return amPm;
}

const formatters = new Map<string, Intl.DateTimeFormat>();

function formatter(language: string, options: Intl.DateTimeFormatOptions): Intl.DateTimeFormat {
  const key = `${language}|${JSON.stringify(options)}`;
  let fmt = formatters.get(key);
  if (!fmt) {
    try {
      fmt = new Intl.DateTimeFormat(language, options);
    } catch {
      fmt = new Intl.DateTimeFormat(undefined, options);
    }
    formatters.set(key, fmt);
  }
  return fmt;
}

/**
 * A time of day ("18:05", "6:05 PM"), with `options` for weekday or date; the zone is the
 * locale's unless `options` bring their own.
 * h23 instead of `hour12: false`, which shows midnight as 24:05 in some browsers.
 */
export function formatTimeOfDay(
  when: number | Date,
  locale: TimeLocale,
  options: Intl.DateTimeFormatOptions = {},
): string {
  return clockFormatter(locale, { timeZone: locale.time_zone, ...options }).format(when);
}

function clockFormatter(locale: TimeLocale, options: Intl.DateTimeFormatOptions) {
  const amPm = useAmPm(locale);
  return formatter(locale.language, {
    ...options,
    hour: amPm ? "numeric" : "2-digit",
    minute: "2-digit",
    hourCycle: amPm ? "h12" : "h23",
  });
}

/** A minute of the day 0-1440 (schedule blocks): "06:30"/"24:00", or "6:30 AM"/"12:00 AM". */
export function formatMinuteOfDay(minutes: number, locale: TimeLocale): string {
  const at = Date.UTC(2023, 0, 1, 0, minutes % 1440);
  if (minutes < 1440 || useAmPm(locale)) return formatTimeOfDay(at, locale, { timeZone: "UTC" });
  // The day end of a schedule block; h23 has no hour 24, so it replaces the "00"
  return clockFormatter(locale, { timeZone: "UTC" })
    .formatToParts(at)
    .map((p) => (p.type === "hour" ? "24" : p.value))
    .join("");
}

/** A whole hour 0-24 on its own ("15", "15 Uhr", "3 PM"). */
export function formatHour(hour: number, locale: TimeLocale): string {
  const amPm = useAmPm(locale);
  return formatter(locale.language, {
    hour: "numeric",
    hourCycle: amPm ? "h12" : "h23",
    timeZone: "UTC",
  }).format(Date.UTC(2023, 0, 1, hour % 24));
}

/** Hour labels of a day axis: bare "0 … 24" with 24 hours, "12 AM … 12 AM" with AM/PM. */
export function axisHour(hour: number, locale: TimeLocale): string {
  return useAmPm(locale) ? formatHour(hour, locale) : String(hour);
}
