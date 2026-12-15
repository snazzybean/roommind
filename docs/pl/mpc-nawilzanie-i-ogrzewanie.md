# MPC nawilżania i ogrzewania

*English: [docs/humidity-and-boiler-mpc.md](../humidity-and-boiler-mpc.md)*

RoomMind steruje temperaturą pokoi uczącym się modelem i sterowaniem predykcyjnym (MPC, *model predictive
control*). Tak samo prowadzi **nawilżacze i osuszacze** w każdym pokoju, a osobny uczący się model obserwuje
każde **źródło ciepła**.

## Nawilżacze i osuszacze

### Co ustawiasz w pokoju

| Ustawienie | Znaczenie |
| --- | --- |
| Encja nawilżacza / osuszacza | `humidifier.*`, `switch.*` lub `input_boolean.*`, którą RoomMind włącza. Osuszać może też klimatyzator z trybem osuszania i wentylacja (tylko gdy powietrze z zewnątrz jest suchsze). |
| Tryb wilgotności | auto (w obie strony), tylko nawilżanie, tylko osuszanie |
| Pasmo komfort i eco | dolna granica (nawilżaj poniżej) i górna (osuszaj powyżej), osobno dla komfortu i eco; pasmo „poza domem” dla nieobecności |
| Harmonogramy wilgotności | własna lista harmonogramów HA z przełącznikiem, jak dla temperatury. Blok może ustawić `humidify_humidity`, `dehumidify_humidity` albo jedno `humidity`, albo `humidifier: false`, żeby nawilżacz nie pracował (np. w nocy). |
| Nawilżanie z wyprzedzeniem | start przed blokiem, który podnosi dolną granicę, do 2 h wcześniej |
| Tryb nastawy | *proporcjonalny*: cel urządzenia przesuwa się między celem pokoju a wartością boost wraz z mocą MPC; *bezpośredni*: cel plus przesunięcie |

Ustawienia › Ochrona przed pleśnią › *Predykcyjne sterowanie nawilżaniem (MPC)* włącza je lub wyłącza dla
wszystkich pokoi (domyślnie włączone); tam też są domyślne granice wilgotności.

### Jak to działa

Każdy pokój ma prosty model wilgoci: wilgotność w pokoju dąży do wilgotności powietrza z zewnątrz przeliczonej
na temperaturę pokoju (wilgotność bezwzględna), nawilżacz ją podnosi, osuszacz, osuszanie klimatyzatora lub
wentylacja obniżają, a ludzie trochę dodają. Rozszerzony filtr Kalmana (EKF) uczy się na bieżąco czterech
wartości z czujnika wilgotności: wymiany powietrza, tempa nawilżania, tempa osuszania i przyrostu, gdy ktoś
jest w pokoju. Otwarte okno uczy się jako silniejsza wymiana powietrza.

Dopóki model nie jest pewny (za duży rozrzut przewidywań), pokój pracuje na prostych progach z histerezą. Gdy
się nauczy, MPC planuje kolejne 2 godziny w blokach po 5 minut (dla wolnych pokoi dłużej, do 12 h): waży
odchylenie od pasma i zużytą energię, patrzy na nadchodzący harmonogram, zaczyna nawilżać przed wyższym celem
i zamienia moc na nastawę urządzenia.

Bez czujnika wilgotności w pokoju cel trzyma własny higrostat urządzenia, a RoomMind tylko je włącza
i ustawia mu cel.

### Encja

Każdy pokój dostaje `humidifier.roommind_<obszar>` (*<Pokój> Humidity*): włącz/wyłącz, ustaw cel albo wybierz
tryb — *normal* (harmonogram), *comfort*, *eco* lub *manual* (trzymaj obecne pasmo). Atrybuty pokazują pasmo,
akcję, moc MPC, czy MPC pracuje i pewność modelu, więc można ich użyć w automatyzacjach i na dashboardzie.
Strona analityki ma kartę modelu wilgotności obok modelu temperatury.

## Źródła ciepła

Każde źródło ma własny model uczony na bieżąco z temperatury zasilania i powrotu, pracy palnika lub podajnika,
temperatury spalin, czujników na grzejnikach i zapisanych zasypów:

- tempo nagrzewania podczas palenia i stygnięcia w podtrzymaniu lub postoju (°C/h);
- rzeczywista sprawność spalania (strata kominowa Siegerta i bilans hydrauliczny);
- spalanie w kg/h i kg/24 h oraz jak rośnie, gdy na dworze jest zimniej;
- straty na rurach między kotłem a grzejnikami (°C i %);
- współczynnik kalibracji zasypu (ile naprawdę dosypano wobec policzonego zużycia);
- błąd przewidywania temperatury zasilania, z którego wynika pewność modelu (0–1).

Po około 20 pomiarach, z czego 8 podczas palenia, i przy błędzie poniżej 2,5 K model jest gotowy. Wtedy
podpowiada **temperaturę zasilania zależną od pogody**: krzywa grzewcza zaczepiona w Twojej zadanej
temperaturze przy 0 °C na zewnątrz (0,85 K na każdy stopień zimniej), ±2 K zależnie od tego, jak mocno grzeją
pokoje, i do +4 K przy zmierzonych stratach na rurach. Podpowiedź widać w analityce kotła obok ustawionej
temperatury; sama nie zmienia nastaw kotła.

Menedżer źródeł ciepła pilnuje też bezpieczeństwa: kotła na paliwo stałe i kominka nigdy nie wyłącza na postoju,
tylko trzyma w podtrzymaniu, pompy startują powyżej minimalnej temperatury i są wymuszane przy przegrzaniu,
podłogówka staje, gdy jest za gorąco, a CWU ładuje się z różnicą temperatur i histerezą.
