# Źródła ciepła i kotłownia

*English: [docs/boiler-room.md](../boiler-room.md)*

RoomMind może sterować źródłem ciepła, które zasila pokoje: kotłem na pellet, ekogroszek lub zasypowym, kotłem
gazowym, olejowym albo elektrycznym, pompą ciepła lub kominkiem z płaszczem wodnym. Każde źródło ma
**rysowany na żywo schemat kotłowni**: kocioł z podajnikiem, pompy, zawory, bufor, bojler, solary, drugie
źródło i wszystkie obiegi z pokojami, które zasilają. To nie jest obrazek: schemat powstaje z Twojego układu
i porusza się według encji z Home Assistanta.

<p align="center"><img src="../images/boiler-room-schematic.png" alt="Schemat kotłowni z kotłem na pellet" width="900"></p>

<p align="center"><img src="../images/boiler-room-tour.gif" alt="Przegląd: kreator, podgląd działania, edycja kotłowni" width="900"></p>

## Szybki poradnik

1. **Źródła ciepła → Dodaj źródło ciepła.** Kreator zadaje po jednym pytaniu na ekranie i tylko te, które mają
   sens dla wybranego kotła: czym grzejesz → paliwo albo strona podajnika → moc → instalacja otwarta czy
   zamknięta → zabezpieczenie przed przegrzaniem → pompa przy kotle czy grawitacja → ochrona powrotu → bufor,
   sprzęgło, wymiennik albo nic (i pojemność bufora) → ciepła woda → ładowanie bojlera i dodatki → solary →
   drugie źródło → obiegi → zawory mieszające → cena paliwa. Każde pytanie ma domyślną odpowiedź pasującą do
   kotła, więc samo „Dalej” daje działającą kotłownię. Na końcu widać podgląd. „Pomiń” prowadzi do gotowych
   układów albo pustego schematu (sam kocioł). Po dodaniu pierwszego źródła przycisk dodawania znika.

   <p align="center"><img src="../images/boiler-room-wizard.png" alt="Pytanie kreatora" width="620"></p>

2. **Podgląd działania.** Zaraz po utworzeniu kotłownia działa tak, jakby wszystko było podłączone: kocioł
   pali, pompy pracują, woda płynie, widać typowe temperatury. Informacja nad schematem mówi, żeby kliknąć
   **Edytuj schemat** i przypisać encje. Pierwsza przypisana encja przełącza schemat na prawdziwe dane.
3. **Edytuj schemat → kliknij element** (kocioł, pompę, zawór, czujnik, zasobnik, bojler…). W okienku po prawej
   wybierasz jego encję i ustawienia. „Dodaj do schematu” dokłada to, czego jeszcze nie ma; element, który
   czegoś wymaga, dodaje to sam (solary na CWU → bojler z dwiema wężownicami, grzałka w buforze → bufor).
   Krzyżyk w okienku elementu go usuwa.

   <p align="center"><img src="../images/boiler-room-editor.png" alt="Edytor schematu" width="900"></p>

4. **Obiegi i pokoje.** Nowy obieg jest najprostszy, bez pompy, zaworu i czujników, bo większość obiegów
   grzejnikowych ich nie ma. Zaznacz pokoje, które zasila; ich głowice i termostaty podłogówki przypiszą się same.
5. **Ustawienia › Kotłownia** (prowadzi tam trybik na karcie źródła): paliwo i ceny, liczniki gazu, oleju i
   energii, bojler elektryczny, prąd kotłowni (pompy, sterownik, podajnik), konserwacja i alarmy.

Ikona różdżki na karcie uruchamia kreator ponownie z Twoimi odpowiedziami; pokoje, encje i nazwy obiegów zostają.

## Co widać na schemacie

- Kolor rury to temperatura: niebieski zimno, fioletowy ciepło, czerwony gorąco. Białe kreski to przepływ,
  szybszy przy większej prędkości pompy lub przepływie. Płomień, dym i wentylator nadążają za mocą palnika,
  temperaturą spalin i nadmuchem.
- Pod odbiornikiem: pokoje z temperaturami; pomarańczowa ramka, gdy te pokoje grzeją.
- **Zabezpieczenia pulsują**: przegrzanie (otwarta wężownica schładzająca, wymuszone pompy), cofnięcie żaru
  w podajniku, za gorące spaliny, zimny powrót (kondensacja), przegrzana podłogówka (pompa staje), ryzyko
  zamarznięcia, wygaśnięcie, odszranianie pompy ciepła.
- **Ostrzeżenia** sprawdzają układ i dane, np. paliwo stałe bez ochrony powrotu, układ zamknięty bez STS,
  podłogówka bez zaworu mieszającego, zawór bez pompy, obieg bez pokoi. Kliknięcie ostrzeżenia pokazuje element.

## Energia i koszty

| Źródło | Liczone z | Cena |
| --- | --- | --- |
| Pellet, ekogroszek, drewno | czujnik opału (kg, g, t), czas pracy podajnika × kg/h, ręczny zapis albo moc ÷ wartość opałowa | za tonę |
| Gaz | licznik gazu (m³, l, kWh) albo moc ÷ wartość opałowa (kWh/m³) | za m³ |
| Olej opałowy | licznik oleju (l, m³, kWh) albo moc ÷ wartość opałowa (kWh/l) | za litr |
| Kocioł elektryczny, pompa ciepła | licznik energii (Wh/kWh/MWh) albo czujnik mocy (W/kW/MW), inaczej stopnie × moc stopnia; pompa ÷ COP | za kWh |
| Bojler elektryczny / grzałka | jej licznik, inaczej czas pracy × moc | prąd |
| Prąd kotłowni (pompy, sterownik, podajnik) | licznik energii lub mocy | prąd |

Prąd ma własną cenę, a gdy jej brak: cenę paliwa źródła elektrycznego albo encję ceny prądu. Koszt całkowity
kotłowni sumuje wszystko. Sprawność źródeł spalinowych liczy się z temperatury spalin (Siegert), gdy jest
czujnik spalin.

## Encje i usługi

Każde źródło dodaje czujniki (stan, zasilanie, powrót, CWU, spaliny, delta T, moc, spalanie chwilowe, opał
i koszt dziś i łącznie), a dla paliwa stałego także opał w zasobniku, zapełnienie popielnika i zużycie komina.
Czujniki binarne zgłaszają alarm przegrzania oraz potrzebę dosypania opału, opróżnienia popielnika
i czyszczenia komina. Nazwy są po polsku, gdy Home Assistant działa po polsku.

- `roommind.log_heat_plant_fuel`: zasyp albo zapis spalonego opału w kg (np. z tagu NFC w kotłowni);
- `roommind.confirm_heat_plant_maintenance`: potwierdzenie zasypu, opróżnienia popielnika lub czyszczenia
  komina; zeruje licznik i zamyka powiadomienie.

## Filtrowanie encji

Ustawienia › Ogólne › *Filtruj encje* (pytanie przy pierwszym uruchomieniu): listy wyboru pokazują tylko
pasujące encje, np. czujniki temperatury dla temperatury, liczniki dla energii, przełączniki dla pompy.

## Uczący się model kotła

Zobacz [MPC nawilżania i ogrzewania](mpc-nawilzanie-i-ogrzewanie.md#źródła-ciepła).
