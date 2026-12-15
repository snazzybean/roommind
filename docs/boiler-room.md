# Boiler room / Kotłownia

*English below.*

## Szybki poradnik

1. **Źródła ciepła → Dodaj źródło ciepła.** Szybki kreator zadaje pytania po kolei, tylko te, które
   mają sens dla wybranego kotła: czym grzejesz → paliwo / strona podajnika → moc → instalacja otwarta czy
   zamknięta → zabezpieczenie przed przegrzaniem → pompa przy kotle → ochrona powrotu → bufor / sprzęgło /
   wymiennik (i pojemność bufora) → ciepła woda → ładowanie bojlera i dodatki → solary → drugie źródło →
   obiegi → zawory mieszające → cena paliwa. Na końcu widać podgląd schematu. Odpowiedzi zapisują się w
   konfiguracji, a ikona różdżki na karcie uruchamia kreator ponownie z nimi (pokoje, encje i nazwy obiegów
   zostają). „Pomiń” prowadzi do gotowych układów albo *Pustego schematu* (sam kocioł po lewej). Po dodaniu
   pierwszego źródła przycisk znika – jedna kotłownia wystarcza.
2. **Dodaj do schematu.** Klikasz po kolei to, co masz: podajnik, komin, wentylator, naczynie, STS, pompę CO,
   ochronę powrotu, bufor / sprzęgło / wymiennik, bojler (z wężownicą lub elektryczny), cyrkulację, grzałki,
   solary, drugie źródło i obiegi. Element, który czegoś wymaga, dodaje to sam (solary → bojler z dwiema
   wężownicami lub bufor, grzałka w buforze → bufor…). Każdy element usuniesz krzyżykiem w jego okienku.
3. **Klikaj elementy.** Kliknięcie kotła, pompy, zaworu, zasobnika czy bojlera otwiera po prawej jego
   okienko: przypisujesz encję z Home Assistant i ustawiasz parametry tego elementu.
4. **Obiegi i pokoje.** „+ Grzejniki”, „+ Podłogówka”… dodaje obieg w najprostszej postaci – bez pompy,
   zaworu i czujników. Edytor zwija się, a nowy obieg ustawia się na środku rysunku. Pompę, zawór
   mieszający i czujniki dodajesz tylko tam, gdzie naprawdę są. Zaznacz pokoje zasilane z obiegu –
   ich głowice i termostaty podłogówki przypiszą się same.
5. **Zapisz schemat.** Typ kotła, encje i ustawienia trafiają wprost do konfiguracji źródła ciepła.
6. **Ustawienia › Kotłownia** (ikona trybika na karcie prowadzi tam): paliwo i ceny (węgiel, pellet, drewno,
   gaz, olej, prąd), liczniki gazu/oleju/energii, bojler elektryczny lub grzałka CWU (licznik albo czas pracy ×
   moc), prąd kotłowni (pompy, sterownik), konserwacja i alarmy. Koszty prądu doliczają się do kosztu
   całkowitego; cena 0 = cena z encji ceny prądu.
7. **Filtrowanie encji** (pytanie przy pierwszym uruchomieniu, potem Ustawienia › Ogólne): listy wyboru
   pokazują tylko pasujące encje, np. same czujniki temperatury dla temperatury.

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
