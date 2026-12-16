# Zmiany względem oryginału

Zmiany względem oryginalnego [snazzybean/roommind](https://github.com/snazzybean/roommind). Fork odgałęził się
przy wersji 2.0.1 (22.11.2026) i jest scalony z oryginałem do 13.12.2026 (`1cc1c41`, 2.2.0), więc wszystko
poniżej dochodzi do aktualnego oryginału. English: [CHANGELOG.md](../../CHANGELOG.md).

Ta gałąź ma wersję 3.0.0-beta.1, podgląd nowej głównej wersji do przeglądu. Wersje forka 2.1.0–2.7.0 były numerowane osobno i nie odpowiadają numerom oryginału.

## Źródła ciepła i kotłownia

- **Zakładka Źródła ciepła**: kotły na pellet, ekogroszek (retortowe), zasypowe na drewno lub węgiel, gazowe,
  olejowe i elektryczne, pompy ciepła i kominki z płaszczem, z priorytetami i źródłami nadrzędnymi. Kotła na
  paliwo stałe i kominka nie wyłącza na postoju, tylko trzyma w podtrzymaniu (minimalna moc, zrzut ciepła przy
  przegrzaniu).
- **Sterowanie źródłem i pompami**: encja źródła (`climate`, `water_heater`, `switch`, `fan`, `input_boolean`),
  encje zadanej temperatury kotła i CWU, tryby (auto, zima, lato tylko CWU, podtrzymanie). Pompa CO
  z minimalną temperaturą i wymuszeniem przy przegrzaniu, pompa podłogówki z czujnikiem i odcięciem przy
  przegrzaniu, pompa CWU z różnicą temperatur i histerezą.
- **Rysowany schemat kotłowni na żywo** (SVG, bez zdjęć): kocioł wg typu, podajnik z lewej lub prawej (ślimak,
  zasobnik zewnętrzny, podciśnieniowy), wentylator, komin, naczynie (otwarte, przeponowe), STS, pompa kotłowa,
  ochrona powrotu (zawór 4D, termostatyczny lub 3D z siłownikiem, pompa przewałowa), bufor, sprzęgło, wymiennik
  płytowy, bojlery (jedna i dwie wężownice, zbiornik w zbiorniku, wężownica w buforze, przepływowo, osobny
  bojler elektryczny), cyrkulacja, grzałki, solary, drugie źródło i dowolne obiegi (grzejniki, podłogówka,
  ściany, klimakonwektory, nagrzewnica, basen, garaż) z zaworami mieszającymi i pompami.
- **Animacja**: kolor rur według temperatury, prędkość przepływu z prędkości pompy lub przepływomierza,
  płomień, dym i wentylator według mocy, spalin i nadmuchu. Zabezpieczenia pulsują (przegrzanie, cofnięcie
  żaru, gorące spaliny, zimny powrót, gorąca podłogówka, mróz, wygaśnięcie, odszranianie), lista ostrzeżeń
  sprawdza układ.
- **Podgląd działania**: zanim przypiszesz encje, schemat działa jak pracująca kotłownia z typowymi wartościami
  i informacją, żeby przypisać encje w „Edytuj schemat”.
- **Edytor**: kliknij element, żeby przypisać encję i ustawienia; paleta „Dodaj do schematu”; elementy
  dokładają to, czego potrzebują (solary → bojler z dwiema wężownicami lub bufor, grzałka w buforze → bufor…)
  i zabierają zależne przy usuwaniu; gotowe układy; pusty schemat; edytor zwija się i centruje nowy element.
- **Kreator przy dodawaniu źródła**: jedno pytanie na ekranie, tylko pasujące do kotła (paliwo, strona
  podajnika, moc, instalacja otwarta czy zamknięta, zabezpieczenie przed przegrzaniem, pompa czy grawitacja,
  ochrona powrotu, bufor/sprzęgło/wymiennik i pojemność, CWU, ładowanie bojlera i dodatki, solary, drugie
  źródło, obiegi, zawory mieszające, cena paliwa). Odpowiedzi są zapisane; różdżka uruchamia kreator ponownie,
  zachowując pokoje, encje i nazwy obiegów.
- **Pokoje przypisane do odbiorników**: każdy obieg ma listę pokoi; ich głowice i termostaty podłogówki trafiają
  do niego. Schemat zastąpił osobne okna odbiorników i podłogówki.
- **Liczenie opału i energii całą dobę**: kg z czujnika, czasu pracy podajnika × wydajność, ręcznego zapisu,
  licznika energii lub mocy ÷ wartość opałowa; gaz (m³, l, kWh), olej (l, m³, kWh), prąd (Wh–MWh lub W–MW);
  bojler elektryczny i prąd kotłowni; koszt każdego źródła, dzienny i całkowity.
- **Obsługa**: poziom zasobnika i prognoza zasypu, popielnik, komin; powiadomienia z przerwą, usługi
  `roommind.log_heat_plant_fuel` i `roommind.confirm_heat_plant_maintenance`.
- **Encje każdego źródła**: stan, temperatury, delta T, moc, spalanie, opał i koszt dziś i łącznie, zasobnik,
  popiół, komin; czujniki binarne przegrzania, zasypu, popiołu i komina. Nazwy po polsku lub angielsku.
- **Analityka kotła** z uczącym się modelem: tempo nagrzewania i stygnięcia, sprawność (Siegert), spalanie
  i jego zależność od pogody, straty na rurach z czujników grzejników, kalibracja zasypu, pewność modelu
  i podpowiedź temperatury zasilania zależnej od pogody.
- **Ustawienia › Kotłownia** na ustawienia zaawansowane; jedno źródło wystarcza, więc przycisk dodawania
  znika po pierwszym.

## Wilgotność

- **Nawilżacze i osuszacze w pokoju**: tylko nawilżanie, tylko osuszanie albo oba; osuszanie klimatyzatora
  i wentylacja suszą też.
- **MPC wilgotności**: uczący się model wilgoci pokoju (EKF: wymiana powietrza, tempo nawilżania i osuszania,
  obecność, otwarte okno), optymalizator z nawilżaniem z wyprzedzeniem przed blokiem harmonogramu, nastawa
  proporcjonalna lub bezpośrednia, progi z histerezą, dopóki model się uczy.
- **Pasma komfort, eco i poza domem** oraz **harmonogramy wilgotności** (własna lista i przełącznik; blok może
  ustawić cele albo wyłączyć nawilżacz na noc).
- **Encja nawilżacza pokoju** `humidifier.roommind_<obszar>` z trybami normal, comfort, eco i manual.
- Karta modelu wilgotności w analityce i statystyki nawilżania.

## Jakość powietrza, harmonogramy i ceny

- Czujniki PM2.5, PM10 i PM1 z progami, histerezą i reakcją oczyszczacza lub wentylacji.
- Harmonogramy klimatyzacji i wentylacji (bramka lub wymuszenie) obok harmonogramów wilgotności.
- Czujnik taryfy Tauron z prognozą na 48 h, tworzony tylko dla Home Assistanta w Polsce lub z PLN.

## Interfejs i języki

- Pełne tłumaczenie na polski; każdy plik `src/locales/<język>.json` jest wczytywany sam.
- Teksty nowych części jako pary polski/angielski z plikami dla innych języków
  (`npm run i18n:template -- <język>`, zobacz [docs/TRANSLATING.md](../TRANSLATING.md)).
- Filtrowanie encji (pytanie przy pierwszym uruchomieniu): listy pokazują tylko pasujące encje.

## Poprawki znalezione przy scalaniu z oryginałem

- Brakujący import `LEARNED_VARIANCE_SHARE` w usłudze analityki (flaga nauczenia obecności dla wilgotności).
- Usługi opisane przez tłumaczenia, jak w oryginale.
