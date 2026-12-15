# Boiler room / Kotłownia

*English below.*

## Szybki poradnik

1. **Źródła ciepła → Dodaj źródło ciepła.** Tworzy kotłownię i od razu otwiera edytor schematu.
2. **Gotowe układy.** Wybierz układ najbliższy Twojej kotłowni (kocioł na pellet z podajnikiem z lewej,
   retortowy z prawej, zasypowy z buforem, gaz ze sprzęgłem, pompa ciepła z buforem, pellet + kominek).
   Potem popraw szczegóły w sekcjach *Kocioł*, *Hydraulika*, *Ciepła woda* i *Dodatkowe źródła*.
3. **Klikaj elementy.** Kliknięcie kotła, pompy, zaworu, zasobnika czy bojlera otwiera po prawej jego
   okienko: przypisujesz encję z Home Assistant i ustawiasz parametry tego elementu.
4. **Obiegi i pokoje.** „+ Grzejniki”, „+ Podłogówka”… dodaje obieg w najprostszej postaci – bez pompy,
   zaworu i czujników. Edytor zwija się, a nowy obieg ustawia się na środku rysunku. Pompę, zawór
   mieszający i czujniki dodajesz tylko tam, gdzie naprawdę są. Zaznacz pokoje zasilane z obiegu –
   ich głowice i termostaty podłogówki przypiszą się same.
5. **Zapisz schemat.** Typ kotła, encje i ustawienia trafiają wprost do konfiguracji źródła ciepła;
   okno ustawień (ikona trybika: paliwo, koszty, konserwacja, alarmy) pokazuje te same wartości.

### Co widać na żywo

- Kolor rury to temperatura: niebieski – zimno, fioletowy – ciepło, czerwony – gorąco.
- Białe kreski płyną, gdy pompa pracuje; szybciej przy większej prędkości pompy lub przepływie.
  Płomień, dym i wentylator przyspieszają z mocą palnika, temperaturą spalin i nadmuchem.
- Pod odbiornikiem: pokoje z temperaturą. Pomarańczowa ramka – pokoje tego obiegu właśnie grzeją.
- **Zabezpieczenia** pulsują: przegrzanie (czerwona poświata, otwarta wężownica schładzająca, wymuszone
  pompy), cofnięcie żaru w podajniku, za gorące spaliny, zimny powrót (kondensacja), przegrzana
  podłogówka (pompa z czerwonym krzyżykiem), ryzyko zamarznięcia, wygaśnięcie, odszranianie pompy ciepła.
- **Ostrzeżenia** sprawdzają układ, np. paliwo stałe bez ochrony powrotu, układ zamknięty bez STS,
  podłogówka bez zaworu mieszającego, zawór bez pompy, obieg bez pokoi. Kliknięcie ostrzeżenia
  pokazuje element.
- Cały schemat zwijasz strzałką w lewym górnym rogu.

## Quick guide

1. **Heat sources → Add heat source** creates a boiler room and opens the schematic editor.
2. **Presets**: pick the closest layout, then adjust *Boiler*, *Hydraulics*, *Hot water* and *Extra sources*.
3. **Click elements** in the drawing to bind a Home Assistant entity and set the element's parameters.
4. **Circuits and rooms**: a new circuit starts minimal (no pump, valve or sensors); the editor folds
   and the circuit is centred. Add parts only where they exist and tick the rooms it feeds.
5. **Save**: type, entities and settings are written to the heat source; the settings dialog
   (gear icon: fuel, costs, maintenance, alarms) shows the same values.

Pipe colour is temperature, moving dashes are flow (faster with pump speed), pulsing outlines are
safety states, and the warnings list checks the layout. Fold the whole schematic with the arrow.
