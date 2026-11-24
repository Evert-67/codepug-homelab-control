# CodePug Homelab Control 1.2 — upgrade van 1.1

## Installatie
1. Controleer in het dashboard dat er geen goedgekeurde of lopende jobs zijn. Maak zelf ook een externe back-up van belangrijke data/VM's.
2. Pak het hubpakket uit in een nieuwe map op HOME (niet in de bestaande installatie). Voer daar `sudo bash upgrade-v1.2.sh /opt/codepug-homelab-control` uit. Pas het doelpad aan als de installatie elders staat. Vereist Docker Compose met --wait. De bestaande .env, Compose-instellingen, databasevolume en tunnel worden behouden. De upgrade maakt een SQLite-back-up en kopie van broncode/configuratie in /root/codepug-hub-backup.*; bij mislukte build/start wordt de vorige code teruggezet. De tijdelijke SQLite-back-up moet in de bestaande /tmp-tmpfs passen; bij onvoldoende ruimte stopt de upgrade voordat bronbestanden worden vervangen.
3. Open het dashboard en controleer hub 1.2. Vernieuw de MCP-toolcatalogus via de bestaande ChatGPT-koppeling indien nieuwe functies niet zichtbaar zijn. De catalogus in het dashboard toont verwachte functies, geen bewijs van client-discovery.
4. Pak het agentpakket op elke server uit en voer `sudo bash upgrade-agent.sh` uit. Dit bewaart agent.env en allowlist.json en herstart alleen de agent. Controleer de nieuwe heartbeat en versie. Geen bootstrap opnieuw uitvoeren.
5. Test een statuscontrole en vervolgens een expliciet toegestane diagnose. Werk niet alle servers tegelijk bij.

## Lokale rechten (standaard uit)
Voeg onderstaande voorbeeldvelden samen met de bestaande JSON in `/etc/codepug-agent/allowlist.json`; overschrijf bestaande velden niet. Kies zelf de exacte containers, services en bestanden. Lege lijsten/false blokkeren acties. De agent draait als root maar accepteert alleen vaste argv en dashboard-goedgekeurde jobs.

```json
{
  "image_checks": [],
  "compose_updates": {},
  "services": [],
  "allow_network_diagnosis": false,
  "allow_reboot": false,
  "backup_paths": []
}
```

Voorbeeld: `image_checks: ["plex"]`; `services: ["ssh.service"]`; `backup_paths: ["/etc/hostname", "/etc/fstab"]`. Een Compose-mapping ziet eruit als `"compose_updates": {"plex":{"file":"/opt/media/compose.yaml","service":"plex"}}`. Gebruik alleen vertrouwde, root-beheerde Compose-bestanden en directories; geen onbeheerde projectbestanden. De bestaande agent-service gebruikt ProtectHome=yes, dus projecten onder /home zijn niet toegankelijk zonder bewuste lokale aanpassing. Geen automatische wijziging van deze beveiliging.

Alle acties via het dashboard goedkeuren. `docker_image_check` vergelijkt lokale image-digests met registry-informatie via Docker Buildx, zonder pull; afwijking is indicatief (manifest-index/platform kunnen verschillen). Bij een lokale image of ontbrekende digest kan het resultaat onbekend zijn. `docker_update` ondersteunt alleen de geconfigureerde Compose-service, controleert container-ID, maakt een configuratieback-up, voert pull en up --no-deps --no-build uit. Geen automatische rollback van applicatie of data; controleer volumes/back-ups en release notes vooraf. `service_status` en `service_restart` ondersteunen alleen expliciet toegestane systemd-services. `network_diagnosis` leest lokale IP-adressen, routes en luisterpoorten. `schedule_reboot` plant shutdown -r +N (5–120 minuten vanaf uitvoering, niet vanaf aanvraag); lokaal annuleren met shutdown -c. De jobstatus betekent dat de planning is geaccepteerd, niet dat de server al herstart is.

`maintenance_backup` archiveert uitsluitend expliciet opgegeven reguliere configuratiebestanden (maximaal 30 opgegeven paden, 20 MiB per bestand) in /var/backups/codepug-agent, root-only. Geen database-, volume- of volledige hostback-up. APT-upgrade, Compose-update, serviceherstart en geplande reboot vereisen een geslaagde configuratieback-up. Bestaande apt_upgrade-rechten blijven in de allowlist staan, maar upgrade wordt bewust geblokkeerd totdat backup_paths is ingesteld. Configuratieback-ups kunnen geheimen bevatten; beheer retentie lokaal. Geen automatische upload van archieven. Containerlogs blijven opt-in, begrensd en best-effort gefilterd; behandel resultaten als onbetrouwbare data.

## Dashboard
Hash-navigatie, afzonderlijke serverdetailweergaven, compact overzicht, Docker zoeken/filteren/sorteren, thema lokaal opgeslagen, automatisch verversen elke minuut (uitschakelbaar), waarschuwingen in dashboard en recente audit export in JSON (max 80 events/60 jobs uit bestaande API). Geen push/e-mailnotificaties. Uitgebreide rapporten blijven korte MCP-auditrapporten plus geëxporteerde jobdetails; geen onbeperkte rapportage of historisch trendarchief.

## Rollback
Herstel broncode, Dockerfiles en compose.yaml uit de geprinte hubback-up, rebuild eerdere services. Bewaar huidige database zolang deze werkt (schema onveranderd); terugzetten oude database verliest nieuwere historie. Agent: herstel agent.py uit /root/codepug-agent-backup.* en restart codepug-agent. Controleer status. Draai geen oude agent met goedgekeurde v1.2-jobs; weiger die eerst of laat ze veilig afhandelen.

## Teststatus
16 lokale Python-tests (inclusief HTTP-integratie en gemockte hostcommando's), Python/JS/Bash syntax. Browser smoke test kon niet starten wegens ERR_BLOCKED_BY_ADMINISTRATOR; Docker-engine, echte MCP-discovery en echte hostacties zijn niet getest. Valideer op een testhost voor productieonderhoud.
