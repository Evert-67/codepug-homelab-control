# Upgrade 1.3.0 → 1.4.0

Gebruik uitsluitend de door de eigenaar ondertekende release. De aanbevolen route is de bestaande centrale release-updater (zie RELEASE-MANAGEMENT.md), met expliciete dashboardgoedkeuring. De updaterprotocolbestanden blijven compatibel met 1.3.

## Handmatige hubupgrade (alternatief)
1. Controleer de ondertekende manifestchecksum en de bijbehorende assetchecksums volgens RELEASE-MANAGEMENT.md. Gebruik de beoordeelde releasecommit als bron voor het installatiescript en de uitgepakte geverifieerde hubasset als softwarebron (kopieer upgrade-v1.4.sh en release/hub-install.sh vanuit die commit naar de uitgepakte map).
2. Rond lopende onderhoudsopdrachten af en maak een externe volume/VM-back-up. Zorg voor voldoende vrije schijfruimte en behoud de oude Docker-images.
3. Voer vanuit de aparte uitgepakte map uit: `sudo bash upgrade-v1.4.sh /opt/codepug-homelab-control`.
4. Controleer versie 1.4.0, dashboard, geschiedenis, alle bestaande agents en MCP. De installer maakt een root-only back-up van bron, .env, Compose en SQLite; laat bestaande instellingen en volumes intact. Bij normale build/start/healthcheck-fouten wordt de eerdere software teruggezet.
5. Upgrade bestaande agents één voor één via de ondertekende releaseprocedure. Gebruik geen bootstrap of nieuwe enrollment voor bestaande agents. Controleer na elke agent de heartbeat, versie en lokale allowlist. Nieuwe optionele rechten blijven uit totdat lokaal expliciet ingesteld.

Bij fouten: stop de uitrol, behoud alle back-ups en volg de rollback-instructies hieronder. Herstel nooit automatisch een oudere database over nieuwere auditgegevens.

## Historische 1.3 upgrade en algemene rollback-instructies

# CodePug Homelab Control 1.3.0 — eenmalige upgrade van v1.2

Dit is een lokaal geteste ontwikkelrelease. Geen productie-installatie of echte Docker-build is uitgevoerd tijdens ontwikkeling. Gebruik eerst een snapshot of externe back-up. Bestaande rechten blijven behouden; release-updates staan standaard uit. Het nieuwe menu is Software & releases; de andere menu's, thema en instellingen blijven behouden.

## 1. Hub op EB-UBU-HOME

1. Laat alle lopende/goedgekeurde onderhoudsopdrachten afronden. Maak een externe back-up van de VM en belangrijke data. Gebruik een apart uitgepakte map, nooit het bestaande installatiepad. Controleer dat de bestaande hub bereikbaar is.
2. Voer in de uitgepakte `codepug-homelab-control` map uit:

   ```bash
   sudo bash upgrade-v1.3.sh /opt/codepug-homelab-control
   ```

   Pas het tweede pad aan als de bestaande installatie elders staat. Vereist Docker Compose met `--wait` en een draaiende hub. Het script maakt in `/root/codepug-hub-backup.*` een code/configuratieback-up en een online SQLite-back-up, en controleert de databaseback-up met `PRAGMA integrity_check`. Het houdt `.env`, de aangepaste Compose-configuratie (alleen bekende image-tags veranderen), databasevolume, sessies en tunnel intact. Oude images moeten beschikbaar blijven voor rollback. Er wordt niet automatisch gepurged. De twee nieuwe release-tabellen worden additief aangemaakt; bestaande tabellen veranderen niet. Bij normale build/start/healthcheck-fouten wordt eerdere code/Compose hersteld en de oude images gestart. De SQLite-back-up wordt niet automatisch teruggezet: dat zou nieuwere auditregels kunnen wissen. Hub-back-up via een in-memory SQLite-kopie heeft vrije container-RAM nodig; als back-up faalt stopt installatie vóór vervanging.
3. Open dashboard en controleer hubversie `1.3.0`, serveroverzicht, historie en **Software & releases**. De MCP-toolcatalogus kan nog verouderd zijn in ChatGPT; vernieuw de bestaande app/koppeling als de twee nieuwe tools niet zichtbaar worden. De hub-installer controleert lokale `tools/list` als MCP al draaide; dat bevestigt niet dat ChatGPT de catalogus heeft vernieuwd.

## 2. Agent op ALLE vier servers

Pak het agentpakket lokaal op ieder van HOME, MEDIA, ARR en RASP1 uit. Voer uit de uitgepakte map uit:

```bash
sudo bash upgrade-agent.sh
sudo systemctl status codepug-agent --no-pager
sudo systemctl status codepug-updater.timer --no-pager
```

Dit installeert een onafhankelijke systemd-oneshot service en timer onder `/opt/codepug-updater` en een root-only spool `/var/lib/codepug-updater`. De agent bewaart `agent.env` en `allowlist.json`; geen herstart van Docker of Linux zelf. De eerdere agentcode en configuratie worden lokaal geback-upt. Controleer in het dashboard of alle vier agents `1.3.0` rapporteren. Doe deze upgrade één voor één. Bootstrap niet opnieuw uitvoeren.

## 3. Release-updates activeren (eenmalig per server)

Volg **RELEASE-MANAGEMENT.md**. Vereist een afgeschermde HTTPS-hub met vertrouwd certificaat, private repository, read-only token, publiek verificatiesleutelbestand en expliciete lokale opt-in. Bestaande monitoring via HTTP blijft beschikbaar maar releases via HTTP worden geweigerd. Geen nieuwe publieke poorten nodig.

## 4. Terugzetten en beperkingen

- Hub: herstel broncode, Dockerfiles en Compose uit de geprinte back-up; start oude images met `docker compose --profile mcp up -d --no-build --wait hub mcp` (laat `mcp` weg als die eerder niet draaide). Herstel SQLite alleen bij noodzakelijke databaserestauratie na stop van alle DB-schrijvers; verlies van latere auditregels mogelijk. Bewaar ook externe VM/volume-back-ups.
- Agent: herstel bij een mislukte eenmalige upgrade `agent.py` uit `/root/codepug-agent-backup.*`; restart `codepug-agent`. Controleer versie en heartbeat. Zet indien nodig `codepug-updater.timer` uit; controleer eerst dat geen release loopt.
- Centrale automatische agentrollback: eerdere code/protocol/VERSION terugzetten en agentservice herstarten wanneer restart of nieuwe heartbeat faalt. Hubrollback: eerdere software/images bij normale fouten. Geen automatische rollback van alle eerder geslaagde servers in een batch; batch stopt. Stroomuitval, force kill of ontbrekende oude images vereisen mogelijk lokaal herstel. Lokale spool behoudt resultaat bij netwerkuitval; een onderbroken worker voert nooit blind dezelfde upgrade opnieuw uit. Als een stap als running blijft hangen, inspecteer eerst de lokale worker/queue en hub; doe geen volgende onderhoudsactie tot de situatie is opgehelderd.
- Geen generieke shell, bestandsexplorer of vrije installatieopdrachten toegevoegd. Softwareontwikkeling vindt in een GitHub-branch plaats, niet rechtstreeks op hosts. Het updaterprotocol v1 accepteert vaste softwarebestanden; wijzigingen aan de updater zelf, unit-files, Compose-schema of destructieve database-migraties vereisen nog een handmatige gecontroleerde upgrade.
- Geen volledige host- of volume-back-up; configuratie/broncode/SQLite zijn de scope. Retentie van root-only backups handmatig bewaken.
- De v1.2-acties en beperkingen staan in `docs/UPGRADE-v1.2.md`; gebruik daar niet het oude installatiecommando.

## 5. Diagnose

```bash
sudo journalctl -u codepug-updater.service -n 80 --no-pager
sudo journalctl -u codepug-agent -n 80 --no-pager
sudo systemctl status codepug-updater.timer --no-pager
```

Logs kunnen gevoelige informatie bevatten. Deel ze alleen na redactie. Geen tokens of private keys naar ChatGPT sturen.
