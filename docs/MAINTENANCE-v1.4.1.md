# 1.4.1 — onderhoud en veilig opruimen

## Acceptatiecriteria (nog niet allemaal geïmplementeerd)
- Docker per server en Compose-project; normale acties via selectie, geen naam overtypen.
- Opruimen: gestopte containers, ongebruikte images, volumes en installatiebestanden afzonderlijk selecteerbaar; gegevens standaard behouden.
- Vooraf servergebonden inventaris en afhankelijkheden, inclusief gedeelde volumes/netwerken/images. Toon geschatte ruimte zonder dubbeltelling; onbekende omvang expliciet tonen.
- Destructieve uitvoering uitsluitend via afzonderlijke expliciete dashboardgoedkeuring, ook bij uitgebreid profiel. Agent controleert lokaal opt-in, actuele object-ID en afhankelijkheden opnieuw; geen force, prune, wildcards of vrije paden. Stop bij afwijking. Bescherm eigen beheercomponenten. Installatiepaden alleen expliciet toegestane roots; geen symlinks. Back-up en extra bevestiging bij dataverlies.
- Centrale lokale rechten inzichtelijk; opt-in blijft lokaal en bestaande restricties worden behouden. Geen automatische uitbreiding van rechten.
- Releases per gekozen agent of hub, met signing, readiness-diagnose, behoud van tokens en rollback; bestaande installaties migreren zonder bootstrap.
- Opslagdiagnose inclusief tmpfs, inodes, grote bestanden en runtime-mappen; beperkte scans en geen uitlezen van geheimen.
- Testen: geweigerde verwijdering bij actieve of gedeelde objecten, gewijzigd plan, offline agent, ontbrekende toestemming, beschermde objecten, padtraversal; browserflow en mobiel; update/rollback.
- Nixopus op HOME is uitsluitend een later, expliciet goed te keuren praktijktest. Geen verwijdering op hosts tijdens ontwikkeling.
