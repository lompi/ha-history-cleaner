# History Cleaner dla Home Assistant

🌐 **Język README** · [🇬🇧 English (EN)](README.md) · 🇵🇱 **Polski (PL)**

[Licencja MIT](LICENSE)

Panel **Czyszczenie historii** wyszukuje historię wyłączonych encji oraz identyfikatorów, których HA już nie widzi. InfluxDB jest opcjonalny. **Skanowanie niczego nie usuwa.**

Stworzyłem integrację do własnego domu. Udostępniam ją w wolnym czasie, bez gwarancji terminów aktualizacji i odpowiedzi. Jeśli HA zaoferuje te funkcje, mogę zalecić przejście na rozwiązanie wbudowane. — Lompi

Przy tworzeniu kodu, testów i dokumentacji korzystałem z pomocy AI. [Narzędzia i autorzy](docs/credits.md)

![Przykładowe wyniki skanowania bez InfluxDB](docs/overview-pl.png)

## Instalacja wersji testowej 1.0.0-beta.1

Zacznij na osobnej instalacji HA. Potrzebujesz konta administratora. **Przed usuwaniem zrób kopię każdej bazy, także zewnętrznej. Przechowuj kopie poza serwerem i sprawdź ich odtworzenie.**

### HACS (niestandardowe repozytorium)

[![Otwórz History Cleaner w HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=lompi&repository=ha-history-cleaner&category=integration)

1. Kliknij przycisk powyżej, aby otworzyć History Cleaner w HACS. Jeśli pojawi się pytanie o dodanie repozytorium, potwierdź je. Jeśli link nie działa, w HACS wybierz **⋮ → Niestandardowe repozytoria** i dodaj `https://github.com/lompi/ha-history-cleaner` jako **Integrację**.
2. Otwórz **History Cleaner**. Wybierz **⋮ → Uwzględnij wersje testowe**, potwierdź przyciskiem **Include**, a następnie wybierz **⋮ → Odśwież informacje**.
3. Sprawdź, czy HACS oferuje **`1.0.0-beta.1`**. Jeśli widzisz skrót commita lub komunikat „Nieznany przedmiot”, wybierz **⋮ → Zainstaluj inną wersję**. Jeśli brakuje bety, przerwij instalację.
4. **Przechodzisz z instalacji ręcznej?** Poczekaj na zakończenie zadań i wykonaj kopię zapasową konfiguracji oraz danych Home Assistant. Następnie przenieś folder `custom_components/history_cleaner` poza `custom_components`. Zachowaj wpis integracji w HA. Z restartem Core poczekaj do zakończenia instalacji przez HACS.
5. Zainstaluj `1.0.0-beta.1`. Jeśli instalacja się nie powiedzie, przywróć przeniesiony folder przed restartem Core.

Jednorazowy wybór bety i włączenie aktualizacji testowych to osobne ustawienia. Jeśli HACS proponuje aktualizację z `1.0.0-beta.1` do `0886e2e`, powtórz krok 2. Ten commit zawiera ten sam kod co wydana beta.

### Instalacja ręczna z ZIP

Pobierz [załączniki do wydania](https://github.com/lompi/ha-history-cleaner/releases/tag/1.0.0-beta.1) — `history-cleaner-1.0.0-beta.1.zip` i plik `.sha256`. W katalogu pobierania uruchom `sha256sum -c history-cleaner-1.0.0-beta.1.zip.sha256`. Po pomyślnej weryfikacji rozpakuj ZIP do katalogu konfiguracji HA. Powinien powstać plik `custom_components/history_cleaner/manifest.json`.

### Po instalacji

Uruchom ponownie Home Assistant Core.

- **Pierwsza instalacja** — wybierz **Ustawienia → Urządzenia i usługi → Dodaj integrację**. Wyszukaj „History Cleaner” lub „Czyszczenie historii”. Jeśli kilka instalacji korzysta z InfluxDB, wskaż tag jednoznacznie oznaczający Twój dom również w starszych danych. W razie wątpliwości wybierz sam podgląd lub pomiń bazę.
- **Przejście na HACS** — otwórz dotychczasowy panel w menu bocznym. Sprawdź zakres danych, ignorowane encje i oczekujące zlecenia. W naszej próbie po restarcie zachowały się ustawienia i lista ignorowanych encji.

## Pierwszy skan

- **Brak w HA** może wynikać ze zmiany nazwy albo chwilowej awarii. **Wyłączona** oznacza, że encja nadal istnieje. Ignorowanie ukrywa wpis dla wszystkich administratorów i można je cofnąć.
- **Stany** to pojedyncze zdarzenia, np. otwarcie okna. **Statystyki** to podsumowania, np. średnia temperatura. Usunięcie podsumowań może pozostawić luki na wykresach. Integracja chroni statystyki Energii również wtedy, gdy nie może wykluczyć ich użycia.
- Wybierz jedną testową pozycję. Sprawdź źródła, wcześniejsze zaznaczenia ukryte przez filtry i granicę czasu. Dla statystyk jest nią początek godziny skanowania. Za pierwszym razem anuluj podgląd.
- Po zatwierdzeniu znika wskazana historia. Encje i automatyzacje pozostają. Zlecenie bez potwierdzenia może jeszcze trwać. Przed ponowieniem wykonaj skan. Miejsce na dysku może zwolnić się później.

![Podgląd usunięcia stanów jednej encji](docs/preview-pl.png)

## Scalanie i pomoc

**Kopiowanie obejmuje tylko InfluxDB 1.x. Jeśli po scaleniu zatwierdzisz też usunięcie stanów lub statystyk z Recordera, te dane znikną bez przeniesienia do nowej encji.**

Sprawdź, czy stare i nowe ID dotyczą tego samego urządzenia. Porównaj historię, skopiuj brakujące punkty i sprawdź kopię. Możesz zachować oryginał. Po przerwaniu lub konflikcie ponów porównanie. Samo podobieństwo nazw nie wystarcza.

Na czas operacji wstrzymaj import, korekty i odtwarzanie historii obu encji. Po zatwierdzeniu integracja ponownie sprawdzi cały zakres. Jeśli wykryje konflikt, nie zacznie kopiować. Przerwanie później może pozostawić częściową kopię. Ponów skan i porównanie przed kolejną próbą.

Po scaleniu integracja usuwa z InfluxDB tylko zweryfikowane punkty według czasu i tagów. Wymaga jednej zgodnej polityki retencji. Duże historie mogą wymagać więcej czasu. Jeśli pozostaną wpisy w sprawdzanym zakresie, czyszczenie Recordera zostanie wstrzymane. Odczyt i usunięcie to osobne operacje. Równoczesna zmiana wartości punktu z tym samym czasem i tagami między nimi nadal grozi utratą danych.

Testy objęły Core 2026.11.0, 2026.11.3, 2026.12.0 i 2026.12.2, SQLite, MariaDB 11.4 i opcjonalnie InfluxDB 1.8.10. MySQL i PostgreSQL są zablokowane. InfluxDB 2 i 3 pozostają poza zakresem. Zmiany wewnętrznych funkcji HA mogą ograniczyć działanie integracji.

Przy niepełnym skanie sprawdź połączenie i uprawnienia konta HA do bazy. Błąd odczytu nie oznacza pustej historii. Przy różnych typach indeksów wstrzymaj usuwanie.

**Naprawa indeksów pozostaje eksperymentalna. Zatrzymuje bazę i może spowodować utratę danych.** Obie wersje językowe skryptu przeszły próbę naprawy i odtworzenia kopii na odizolowanym HA OS 18.4 z aplikacją InfluxDB v1 6.0.1 (serwer 1.13.2). [Wyniki próby i instrukcja odzyskiwania po angielsku](docs/recovery.md).

W razie nieoczekiwanej utraty danych przerwij operacje i odtwórz bazę ze sprawdzonej kopii. Cofnięcie wersji integracji nie odzyska historii. Zgłoszenia przyjmuję po polsku i angielsku. [Poufne zgłoszenia](SECURITY.md).
