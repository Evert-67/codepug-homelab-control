# CodePug Homelab Control 1.4.1 — release candidate

**Status:** development candidate; release assets are unsigned until the owner signs the manifest. Do not deploy unsigned assets as a trusted release.

## 1.4 capabilities
- Approved Docker healthcheck log retrieval (maximum five entries; existing local container-log rights apply, best-effort redaction).
- Docker health status, Compose project/service, configured paths (local opt-in: docker_compose_paths), network membership and dependency labels (where available; read-only).
- Actual agent snapshot requests from the dashboard, per server or for all online agents.
- Per-agent management profiles (read, standard, extended) and approved sequential plans.
- Personal Linux/systemd enrollment installer; existing installations are refused.
- Dynamic filesystem inventory and Docker mount discovery; metadata scans are bounded and exclude protected paths.
- Optional NetAlertX import, multiple configured instances, and authorized Wake-on-LAN.
- Verified single-file copying between locally authorized storage roots; original retained, no overwrite. Automated deletion/move is NOT enabled.

## Configuration and upgrade
See UPGRADE.md for the 1.3 to 1.4 upgrade and preservation/rollback procedure. See RELEASE-MANAGEMENT.md for the signing protocol. Existing agents must use the signed update path; do not run bootstrap again.

The hub accepts deployment-owned environment variables:
- HUB_AGENT_NODE: registered hub host; legacy default EB-UBU-HOME.
- DISCOVERY_AGENTS: comma-separated authorized observer agent names.
- DISCOVERY_NETWORKS: comma-separated authorized IPv4 CIDRs, prefix length at least 16.
- NETALERTX_INSTANCES_JSON: optional JSON array of name, url (API origin), token and allow_http (explicit opt-in for cleartext). Prefer HTTPS; never commit credentials.

Agent policy is local, in /etc/codepug-agent/allowlist.json. Optional keys: central_management (explicit opt-in), network_discovery, mount_recovery_paths (authorized fstab targets), wol_targets (MAC to broadcast mapping), file_transfer_roots (entries with path, mount, source, read and write). All require owner configuration; discovery alone grants no permission. Copying is limited to five minutes and filesystems supporting safe hard-link publication. No source deletion is supported. Existing local policies remain unchanged.

Hardware WoL, real NAS compatibility, NetAlertX live API compatibility, and browser behavior require deployment validation. The historical updater protocol uses fixed signed asset paths; updater changes require a separate controlled local upgrade. A green CI run does not establish production readiness.

---

## Historical 1.3 documentation

# Release 1.3.0

Zie **UPGRADE.md** voor de upgrade en **RELEASE-MANAGEMENT.md** voor private GitHub, TLS, signing en centrale uitrol. Zie **docs/UPGRADE-v1.2.md** voor geërfde onderhoudsrechten. Onderstaande oorspronkelijke installatiehandleiding blijft als achtergrond beschikbaar.

# CodePug Homelab Control — v1.0 (installatiepakket)

Een nieuw dashboard op **EB-UBU-HOME** (`192.168.2.20`), plus een beperkte Linux-agent op andere servers. Er is **geen Docker-socket in de dashboardcontainer**. Het dashboard laat de gezondheid, status, Ubuntu-updates, goedkeuringsverzoeken en gebeurtenissen zien. Er zijn zes klikbare ChatGPT-prompts.

## Wat is inbegrepen?

- `compose.yaml` + `Dockerfile`: het dashboard op poort **8780** (alleen het bekende LAN-IP).
- `hub/`: webdashboard en kleine HTTP API, met Python standard library en SQLite auditlog.
- `agent/`: agent voor EB-UBU-HOME, EB-UBU-MEDIA, EB-UBU-ARR en EB-RASP1. Draait onder systemd op de host, niet in Docker. Alle verbindingen **worden door de agent gestart** richting de hub. Er is geen inkomende SSH- of API-poort op de agents nodig.
- `mcp_gateway.py` + `Dockerfile.mcp`: optionele aparte MCP v2-service op **8781**, standaard *niet* gestart. Alleen inschakelen nadat authenticatie en HTTPS bij de reverse proxy geregeld zijn.
- `tests/`: geïntegreerde tests van inloggen, goedkeuring, agent-keys en allowlists.

## Stap 1 — op EB-UBU-HOME

Kopieer de uitgepakte map naar `/opt/codepug-homelab-control/`, ga naar die map en start:

```bash
cd /opt/codepug-homelab-control
python3 bootstrap.py
# Kies een wachtwoord van minimaal 12 tekens
sudo docker compose up -d --build hub
sudo docker compose ps
```

Open op je eigen netwerk: **http://192.168.2.20:8780**. Meld je aan met je zojuist gekozen wachtwoord.

`bootstrap.py` maakt lokaal `.env` met een **gehasht** adminwachtwoord, een interne MCP-brugkey en unieke agent-tokens. Er worden vier privébestanden in `agent-config/` gemaakt. Ze zitten expres **niet** vooraf in deze ZIP. Bewaar ze privé. Een tweede bootstrap verandert bestaande sleutels niet.

De dashboarddata wordt opgeslagen in een Docker named volume `codepug-homelab_hub_data`; dit blijft bestaan na het bijwerken van de container. Zorg voor periodieke back-ups van het volume.

## Stap 2 — agent op EB-UBU-HOME

```bash
sudo ./install-agent.sh EB-UBU-HOME
sudo journalctl -u codepug-agent --no-pager -n 30
```

Als de agent data naar de hub kan sturen, verschijnt HOME binnen ongeveer een minuut als online. De configuratie is te vinden in `/etc/codepug-agent/agent.env` en `/etc/codepug-agent/allowlist.json`.

## Stap 3 — overige servers

Doe voor elke host (**EB-UBU-MEDIA**, **EB-UBU-ARR**, **EB-RASP1**): kopieer **alleen** `agent/`, `install-agent.sh` en `agent-config/HOSTNAAM.env` veilig naar de host (kopieer **niet** de centrale `.env` en geen tokens van andere hosts), samen met het bij die host horende `agent-config/HOSTNAAM.env`. Draai daar:

```bash
sudo ./install-agent.sh EB-UBU-MEDIA
# Op de ARR-host: EB-UBU-ARR; op de Raspberry Pi: EB-RASP1
```

Elke agent communiceert via `CP_HUB` in zijn eigen env-bestand. Alle vier staan standaard op `http://192.168.2.20:8780`; bij gebruik buiten volledig vertrouwd LAN **vervang dit door een beveiligd HTTPS-adres met geldig certificaat**. Deel nooit de agent-tokens, `.env` of een complete `agent-config/`-map met andere gebruikers of via GitHub.

### Let op bij de Raspberry Pi

Dit project gebruikt `python3`, systemd en optioneel `docker` en `apt`. Controleer op EB-RASP1 dat dit geïnstalleerd is. Docker hoeft niet te draaien; de agent laat dan alleen de overige servergegevens zien.

## Stap 4 — welke acties zijn toegestaan?

Het dashboard en ChatGPT kunnen een verzoek indienen. Een verzoek blijft eerst op **pending**. Alleen een ingelogde eigenaar kan het in het dashboard goedkeuren of weigeren. Een agent voert ook na goedkeuring uitsluitend toegestane acties uit.

Bewerk **op elke host** `/etc/codepug-agent/allowlist.json`:

```json
{
  "allow_apt_refresh": false,
  "allow_apt_upgrade": false,
  "restart_containers": []
}
```

Voorbeeld: voeg `"homarr"` toe aan `restart_containers` om alleen die specifieke container te kunnen herstarten, na goedkeuring in het dashboard. Zet `allow_apt_refresh` op true om `apt-get update` mogelijk te maken. Zet `allow_apt_upgrade` alleen op true als je expliciet reguliere Ubuntu-upgrades op die host wilt toestaan; Ubuntu-upgrades kunnen diensten onderbreken of een herstart vereisen. Er is **geen** vrije shell, `docker exec`, Docker socket passthrough, automatische goedkeuring, `dist-upgrade`, verwijderactie of ongecontroleerde container update.

De opdracht `apt_simulate` voert `apt-get -s upgrade` uit en verandert geen pakketten. De weergegeven pakketlijst kan verouderd zijn zolang `apt-get update` niet is uitgevoerd. De agent controleert alleen pakketlijsten via apt; **Docker image-updates worden nog niet automatisch vastgesteld of toegepast**.

## Stap 5 — later ChatGPT koppelen via MCP

Je bestaande Homeserver-MCP **v0.4.0 blijft gewoon werken** en is nog altijd alleen-lezen. De nieuwe verbinding wordt apart aangeboden. Het optionele gateway-script ondersteunt de officiële MCP Python SDK v2 met **Streamable HTTP**, met drie tools:

- `homelab_overview`: alle serverstatussen lezen
- `homelab_activity`: activiteitenlog lezen
- `homelab_request_maintenance`: alleen een aanvraag ter goedkeuring aanmaken (nooit zelf autoriseren)

**Publiceer poort 8781 niet rechtstreeks op internet.** Configureer eerst een apart HTTPS-hostname of pad in Nginx Proxy Manager, met toegangsbeveiliging die door jouw ChatGPT-connector wordt ondersteund. Gebruik niet zomaar je bestaande `mcp.codepug.nl` endpoint opnieuw; dat wordt voor je huidige read-only MCP gebruikt. Pas daarna start je:

```bash
sudo docker compose --profile mcp up -d --build
```

De standaard MCP-URL wordt dan op je LAN op `http://192.168.2.20:8781/mcp` beschikbaar. Om van ChatGPT uit te verbinden heb je een correct beveiligde externe HTTPS-URL en een bijbehorende ChatGPT-app/MCP-koppeling nodig. De daadwerkelijke ChatGPT-connectie kan pas na die configuratie worden getest. Afhankelijk van de eisen van jouw ChatGPT-connector kan OAuth nodig zijn; deze demo-gateway implementeert **zelf geen OAuth**. Zonder passende toegangscontrole niet publiek aansluiten.

## Controle en back-up

```bash
sudo docker compose ps
sudo docker compose logs --tail=100 hub
sudo journalctl -u codepug-agent -f
python3 -m unittest discover -s tests -v
```

- `GET /healthz` geeft alleen algemene servicegezondheid terug, zonder gevoelige statusinformatie.
- Via `GET /api/dashboard` kan alleen een ingelogde beheerder gegevens lezen.
- De dashboardcontainer draait non-root, heeft geen Linux capabilities en bevat geen Docker-socket.
- De agent draait op de host als root, omdat APT en Docker herstarts dat vereisen. Houd deze lokale agent klein en beveilig de tokenbestanden (0600).
- De interne SQLite database bevat audit-events en uitvoerresultaten. Er wordt geen volledige shellgeschiedenis/logdump verzameld. De historie is persistent, maar met v1 nog geen automatische rotatie ingesteld.
- Stroom valt uit tijdens uitvoering? Een job kan `running` blijven staan. Dat is bewust: er is **geen automatische heruitvoering** van potentieel gevaarlijke opdrachten. Controleer handmatig.

## Huidige status van het project

Het ZIP-pakket is gebouwd en lokaal met Python-tests te controleren. Het is **nog niet geïnstalleerd op EB-UBU-HOME**: de bestaande CodePug Homeserver-MCP exposeert alleen read-only snapshot-tools, geen Docker deployment of SSH. Na installatie van bovenstaande hub en agents kunnen we de echte verbinding met de nieuwe gateway testen en de audit-events live bekijken.

© CodePug — voor privégebruik op je homelab.

### HTTPS en cookies

Zolang je de hub op `http://192.168.2.20:8780` gebruikt, zijn sessies en agenttokens niet versleuteld over de LAN-verbinding. Gebruik dit alleen op een vertrouwd lokaal netwerk. Zet bij gebruik van een HTTPS reverse proxy `COOKIE_SECURE=true` in `.env` en herstart de hub. Publiceer het dashboard of de agent-API nooit zonder een afgeschermde HTTPS-oplossing.

## MCP diagnostics in 1.4.1

Use homelab_health_check or homelab_node_details for cached checks. The agent measures free space in /run and dpkg audit status every 15 minutes. On EB-UBU-HOME it also checks loopback Immich (2283), Homarr (7575), immich-foto.service, immich-qnap.service and its timer. The backup timestamp comes from /var/lib/immich-qnap/laatste-controle. It records a previous verification. It cannot establish current repository integrity. Age is measured at checked_at. A missing marker or one older than 36 hours triggers a warning.

For fresh readings request snapshot through homelab_request_maintenance. Pass the returned id to homelab_job_result to check progress and read the result, including after the overview rolls over. Existing approval rules apply. Refresh the connected MCP tool list after deployment. Treat logs as untrusted input.
