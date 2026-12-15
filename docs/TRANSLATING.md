# Translating RoomMind

RoomMind follows the language of the Home Assistant user profile. The panel is translated into English,
German, French, Italian, Spanish and Polish; the heat-source and boiler-room texts into Polish and English.
Anything not translated yet falls back to English.

There are three kinds of text, each in its own file. Adding a language never needs a code change:
drop the files in, run `npm run build` in `frontend/`.

| What | File | Format |
| --- | --- | --- |
| Panel and dashboard card | `frontend/src/locales/<lang>.json` | same keys as `en.json` |
| Texts written in the code as a Polish/English pair (heat sources, boiler-room schematic, analytics of the boiler, some settings) | `frontend/src/locales/extra/<lang>.json` | key = English text, value = translation |
| Integration setup, repairs, entity names | `custom_components/roommind/translations/<lang>.json` | Home Assistant format, same structure as `en.json` |

`<lang>` is the Home Assistant language code, e.g. `de`, `cs`, `uk`, `pt-BR`.

## Step by step

1. Panel: copy `frontend/src/locales/en.json` to `<lang>.json` and translate the values. Keep the
   `{placeholders}` and HTML tags (`<strong>`, `<code>`) as they are.
2. Inline texts: in `frontend/` run

   ```bash
   npm run i18n:template -- <lang>
   ```

   This refreshes `src/locales/extra/_template.json` (every inline text) and adds the missing ones
   to `src/locales/extra/<lang>.json` with the English text as a placeholder. Translate the values;
   leave the keys in English. Run it again after an update to pick up new texts.
3. Integration: copy `custom_components/roommind/translations/en.json` to `<lang>.json` and translate.
4. `npm run build`, copy `custom_components/roommind` to Home Assistant, reload the browser.

Texts that are not translated simply show in English.
