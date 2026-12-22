import { describe, expect, test } from "vitest";
import {
  axisHour,
  displayTimeZone,
  formatHour,
  formatMinuteOfDay,
  formatTimeOfDay,
  haTimeZone,
  timeLocale,
  useAmPm,
} from "./time-format";

// 2026-11-12 18:05 UTC
const evening = Date.UTC(2026, 10, 12, 18, 5);
const utc = { timeZone: "UTC" };
// ICU puts a narrow no-break space before AM/PM
const plain = (s: string) => s.replace(/[  ]/g, " ");
const browserAmPm = new Date(2023, 0, 1, 22).toLocaleString().includes("10");

describe("useAmPm", () => {
  test("a fixed choice in the profile wins over the language", () => {
    expect(useAmPm({ language: "en", time_format: "24" })).toBe(false);
    expect(useAmPm({ language: "de", time_format: "12" })).toBe(true);
  });

  test("'language' and a missing setting follow the language", () => {
    expect(useAmPm({ language: "en", time_format: "language" })).toBe(true);
    expect(useAmPm({ language: "de", time_format: "language" })).toBe(false);
    expect(useAmPm({ language: "en-GB" })).toBe(false);
    expect(useAmPm({ language: "en" })).toBe(true);
  });

  test("'system' follows the browser, not the language", () => {
    expect(useAmPm({ language: "de", time_format: "system" })).toBe(browserAmPm);
    expect(useAmPm({ language: "en", time_format: "system" })).toBe(browserAmPm);
  });
});

describe("timeLocale", () => {
  test("takes the time format from the profile", () => {
    expect(timeLocale({ language: "en", locale: { language: "en", time_format: "24" } })).toEqual({
      language: "en",
      time_format: "24",
    });
  });

  test("without a locale (old frontend) the language decides", () => {
    expect(timeLocale({ language: "de" })).toEqual({ language: "de", time_format: undefined });
  });

  test("a separate language wins over hass.language", () => {
    expect(
      timeLocale({ language: "de", locale: { language: "de", time_format: "12" } }, "fr"),
    ).toEqual({ language: "fr", time_format: "12" });
    expect(timeLocale(undefined, "it")).toEqual({ language: "it", time_format: undefined });
  });
});

describe("formatTimeOfDay", () => {
  test("English with 24 hours chosen in the profile (#657)", () => {
    expect(formatTimeOfDay(evening, { language: "en", time_format: "24" }, utc)).toBe("18:05");
  });

  test("German with 12 hours chosen in the profile", () => {
    expect(plain(formatTimeOfDay(evening, { language: "de", time_format: "12" }, utc))).toBe(
      "6:05 PM",
    );
  });

  test("the language's own clock", () => {
    expect(plain(formatTimeOfDay(evening, { language: "en" }, utc))).toBe("6:05 PM");
    expect(formatTimeOfDay(evening, { language: "de" }, utc)).toBe("18:05");
  });

  test("midnight is 00:05 with 24 hours, never 24:05", () => {
    const early = Date.UTC(2026, 10, 12, 0, 5);
    expect(formatTimeOfDay(early, { language: "en", time_format: "24" }, utc)).toBe("00:05");
    expect(plain(formatTimeOfDay(early, { language: "en", time_format: "12" }, utc))).toBe(
      "12:05 AM",
    );
  });

  test("keeps weekday and date options", () => {
    expect(
      formatTimeOfDay(evening, { language: "en", time_format: "24" }, { ...utc, weekday: "short" }),
    ).toBe("Thu 18:05");
  });
});

describe("formatMinuteOfDay", () => {
  test("24 hours: HH:MM, the day end stays 24:00", () => {
    const loc = { language: "en", time_format: "24" };
    expect(formatMinuteOfDay(0, loc)).toBe("00:00");
    expect(formatMinuteOfDay(390, loc)).toBe("06:30");
    expect(formatMinuteOfDay(1440, loc)).toBe("24:00");
  });

  test("the language's separator, also for the day end", () => {
    const fi = { language: "fi", time_format: "24" };
    expect(formatMinuteOfDay(390, fi)).toBe(formatTimeOfDay(Date.UTC(2023, 0, 1, 6, 30), fi, utc));
    expect(formatMinuteOfDay(1440, fi)).toBe(formatMinuteOfDay(0, fi).replace(/^00/, "24"));
  });

  test("12 hours: with AM/PM, the day end is midnight", () => {
    const loc = { language: "en", time_format: "12" };
    expect(plain(formatMinuteOfDay(0, loc))).toBe("12:00 AM");
    expect(plain(formatMinuteOfDay(1110, loc))).toBe("6:30 PM");
    expect(plain(formatMinuteOfDay(1440, loc))).toBe("12:00 AM");
  });
});

describe("hour labels", () => {
  test("formatHour follows the time format", () => {
    expect(formatHour(15, { language: "en", time_format: "24" })).toBe("15");
    expect(plain(formatHour(15, { language: "en", time_format: "12" }))).toBe("3 PM");
  });

  test("axis hours stay bare numbers with 24 hours", () => {
    expect(axisHour(24, { language: "de" })).toBe("24");
    expect(axisHour(15, { language: "en", time_format: "24" })).toBe("15");
    expect(plain(axisHour(15, { language: "en", time_format: "12" }))).toBe("3 PM");
    expect(plain(axisHour(24, { language: "en", time_format: "12" }))).toBe("12 AM");
  });
});

describe("displayTimeZone", () => {
  const config = { unit_system: { temperature: "°C" }, time_zone: "Asia/Tokyo" };

  test("profile server uses Home Assistant's zone", () => {
    expect(displayTimeZone({ config, locale: { language: "en", time_zone: "server" } })).toBe(
      "Asia/Tokyo",
    );
  });

  test("local, unset or no locale use the browser's zone", () => {
    expect(displayTimeZone({ config, locale: { language: "en", time_zone: "local" } })).toBe(
      undefined,
    );
    expect(displayTimeZone({ config, locale: { language: "en" } })).toBe(undefined);
    expect(displayTimeZone({ config })).toBe(undefined);
    expect(displayTimeZone(undefined)).toBe(undefined);
  });

  test("an unknown server zone falls back to the browser's", () => {
    const bad = { ...config, time_zone: "Mars/Olympus" };
    expect(haTimeZone({ config: bad })).toBe(undefined);
    expect(displayTimeZone({ config: bad, locale: { language: "en", time_zone: "server" } })).toBe(
      undefined,
    );
  });

  test("timeLocale carries the zone and formatTimeOfDay shows in it", () => {
    const hass = {
      language: "en",
      config,
      locale: { language: "en", time_format: "24", time_zone: "server" },
    };
    expect(formatTimeOfDay(evening, timeLocale(hass))).toBe("03:05");
    const local = { ...hass, locale: { ...hass.locale, time_zone: "local" } };
    expect(timeLocale(local).time_zone).toBe(undefined);
  });

  test("an explicit zone in the options wins", () => {
    expect(
      formatTimeOfDay(evening, { language: "en", time_format: "24", time_zone: "Asia/Tokyo" }, utc),
    ).toBe("18:05");
  });
});
