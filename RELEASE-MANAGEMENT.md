# CodePug Homelab — private GitHub en releasebeheer

## Vertrouwensmodel

ChatGPT kan broncode in de private GitHub-repository ontwikkelen en een releaseplan aanvragen, maar kan geen dashboardgoedkeuring geven. GitHub levert softwarebestanden; de hosts vertrouwen uitsluitend een lokaal vastgelegde publieke sleutel, een vaste repository en het door de eigenaar goedgekeurde `versie@sha256(manifest)`-paar. De updater draait root omdat hij bestaande software vervangt; onderteken dus uitsluitend gereviewde, vertrouwde code. Een handtekening is geen sandbox en bewijst op zichzelf niet dat de software veilig is. Bewaar de private sleutel buiten hosts, repository en ChatGPT. Release-updates vereisen geverifieerde HTTPS naar de hub, ook op het LAN. Het oorspronkelijke HTTP-verkeer is niet beschermd tegen onderschepping.

## A. Eenmalige GitHub-configuratie

1. Maak een nieuwe PRIVATE repository aan (voorgesteld `Evert-67/codepug-homelab-control`, naam naar keuze; nog niet aangemaakt door dit pakket). Voeg de repository toe aan de GitHub-connector in ChatGPT. Bescherm `main`, gebruik branches en pull requests. Beperk wie workflowbestanden, release-tags en protected environments mag wijzigen. Voeg alleen de broncode uit dit pakket toe; nooit live `.env`, agent-config, SQLite-backups, tokens of sleutels.
2. Upload de uitgepakte broncode naar die repository (bijvoorbeeld via GitHub Desktop, of vanuit de UITGEPAKTE bronmap met lokale Git/GitHub CLI na inloggen):

   ```bash
   git init -b main
   git add .
   git diff --cached --stat
   git status --short
   git commit -m 'CodePug Homelab Control 1.3.0'
   gh repo create codepug-homelab-control --private --source=. --remote=origin --push
   ```

   Als de repository al bestaat, voeg die URL als `origin` toe en push volgens de bestaande branchregels; maak geen tweede repo. De workflow `.github/workflows/ci.yml` draait unit/API-tests, syntaxcontroles en Docker-builds en levert unsigned release-assets op. Docker-build en GitHub CI zijn niet in de ontwikkelcontainer uitgevoerd.
3. Maak per server bij voorkeur een aparte fine-grained GitHub PAT, alleen voor deze repository, **Contents: Read-only**, met beperkte levensduur; geen write/release/adminrechten. GitHub-downloads verlopen via officiële API, exacte release-tag en asset-ID, met veilige HTTPS-redirects zonder doorsturen van token. Token lokaal invoeren en niet in chat, source of screenshots opnemen.

## B. Eenmalige signing key

Maak op een vertrouwde beheercomputer een sleutel aan. Bijvoorbeeld met OpenSSL:

```bash
umask 077
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out codepug-release-private.pem
openssl pkey -in codepug-release-private.pem -pubout -out codepug-release-public.pem
openssl pkey -pubin -in codepug-release-public.pem -outform DER | sha256sum
```

Bewaar private sleutel offline. Alleen `codepug-release-public.pem` gaat naar alle vier hosts. Controleer fingerprint via een vertrouwde route. Geen private sleutel op een agent. Keyrotatie is een bewuste lokale beheerhandeling. Als een key is gecompromitteerd: release-opt-in onmiddellijk intrekken, stop actieve uitrol, onderzoek hosts en vervang sleutel/tokens.

## C. Eenmalig per server (HOME, MEDIA, ARR en RASP1)

1. Zorg dat alle vier agents de hub via een intern bereikbaar HTTPS-adres kunnen bereiken (bijv. een bestaande lokale reverse proxy met correct certificaat, zonder public exposure). Gebruik de werkelijke hostnaam, geen voorbeeld. Route naar hubpoort 8780, behoud authenticatie en restricties. Zorg dat de CA op alle hosts wordt vertrouwd; geen `-k` of TLS-verificatie uitschakelen. Als de agents eerder via onveilig HTTP liepen, roteer tokens indien onderschepping mogelijk was. Configureer ook de dashboardcookie `COOKIE_SECURE=true` in de bestaande hub-`.env` en pas de gewijzigde containeromgeving toe (`sudo docker compose up -d hub` vanuit de hubmap). Het releaseplan wordt geblokkeerd zolang deze instelling niet actief is. De eigenaar keurt releases uitsluitend via de beveiligde dashboard-URL goed. Sluit onbeveiligde dashboardtoegang af op firewall/proxy; lokale servicepoort blijft voor tunnel/interne proxy waar nodig.
2. Bewaar de publieke sleutel en maak een root-only release-configuratie:

   ```bash
   sudo install -o root -g root -m 644 codepug-release-public.pem /etc/codepug-agent/release-public.pem
   sudo install -o root -g root -m 600 /dev/null /etc/codepug-agent/release.json
   sudoedit /etc/codepug-agent/release.json
   ```

   De `install /dev/null` opdracht is alleen voor een NIEUW bestand; herhaal hem niet bij een bestaande config. Inhoud:

   ```json
   {"repository":"Evert-67/codepug-homelab-control","token":"VUL_HIER_LOKAAL_READ_ONLY_TOKEN_IN"}
   ```

   Optioneel op HOME: `"hub_path":"/opt/codepug-homelab-control"` (default). Dit pad moet root-beheerd zijn, zonder symlinks. Bij afwijkende installatiemap lokaal aanpassen.
3. Wijzig met `sudoedit /etc/codepug-agent/agent.env` uitsluitend `CP_HUB=https://<werkelijke-interne-hubhostnaam>`; behoud alle andere velden. Voeg vervolgens via `sudoedit /etc/codepug-agent/allowlist.json` de eigenschap `"allow_release_updates": true` toe (niet hele bestand overschrijven). Verifieer JSON zonder secrets te printen:

   ```bash
   sudo python3 -m json.tool /etc/codepug-agent/release.json >/dev/null
   sudo python3 -m json.tool /etc/codepug-agent/allowlist.json >/dev/null
   sudo chown root:root /etc/codepug-agent/release.json /etc/codepug-agent/allowlist.json
   sudo chmod 600 /etc/codepug-agent/release.json /etc/codepug-agent/allowlist.json
   sudo systemctl restart codepug-agent
   sudo systemctl is-active codepug-updater.timer
   ```

   Controleer in Software & releases of alle vier agents 'Lokaal gereed' melden. Dat is een lokale configuratie-/timercheck plus recente heartbeat, geen bewijs dat GitHub-token of sleutel al bij een echte release is gevalideerd. Lokale opt-in is NIET de toestemming voor een concrete upgrade; die volgt altijd in dashboard.

## D. Iedere volgende release (bijvoorbeeld 1.4.0)

- Maak in GitHub een ontwikkelbranch, pas software en tests aan, verhoog `VERSION`, `VERSION`-constante in `agent/agent.py` en `hub/server.py`, dashboard-buildtekst en Compose-image-tags. Houd protocolkopieën identiek. Wijzig geen live gegevens of sleutels. Review en merge pull request; check succesvolle CI inclusief Docker-builds. Updaterprotocol v1 ondersteunt additive DB-schema's en vaste assetbestanden (zie `release/build_release.py`); een nieuw bestand of schema in de vaste payload, updater-/systemd-/Compose-wijziging of destructieve migratie vereist handmatige overgang. Niet deployen vanuit losse branches of ongeteste builds.
- Kies signingwijze:
  - Standaard offline: download unsigned release-assets van de geslaagde CI-run van de gereviewde commit. Controleer bron, manifest en checksums. Onderteken vanuit die assetmap:

    ```bash
    openssl dgst -sha256 -sign /VEILIG/PAD/codepug-release-private.pem -out manifest.sig manifest.json
    sha256sum manifest.json
    gh release create v1.4.0 codepug-agent.zip codepug-hub.zip manifest.json manifest.sig --target <GEREVIEWDE_COMMIT_SHA> --title 'CodePug 1.4.0' --notes 'Gereviewde release'
    ```

    Gebruik de werkelijke versie en SHA, en draai `gh` met de juiste private repo geselecteerd. Geen bestaande tag/release vervangen.
  - Optioneel geautomatiseerd: workflow `publish-release.yml` test en bouwt de opgegeven gereviewde commit en publiceert na goedkeuring door GitHub-environment `release-signing`. Configureer eerst verplichte eigenaar-review, deployment branch restrictions (alleen vertrouwde main), protected workflows/branches en tagregels; pas DAN environment secret `CODEPUG_RELEASE_PRIVATE_KEY` toevoegen. Laat ChatGPT en andere onbetrouwbare actors nooit signing-workflow, secret of approval wijzigen. Gebruik deze optionele route niet als jouw GitHub-plan geen adequate environment-protectie biedt; gebruik offline signing. De key blijft bij offline signing buiten GitHub, wat de voorkeur heeft. De workflow is meegeleverd maar niet live getest. Pin ook artifact-actions op door jou gereviewde commit-SHA's voor productiegebruik. Releasejobs krijgen geen signing-secret tijdens kandidaat-tests/builds. Het signing-job voert geen code uit uit het kandidaat-artifact.
- Noteer de volledige SHA256 van `manifest.json`. Open Software & releases of vraag ChatGPT met `homelab_request_release(version, manifest_sha256, reason)` om een voorstel. Controleer hash, release en doelservers in het dashboard, en keur goed.
- Batch: MEDIA → ARR → RASP1 → HOME-agent → HOME-hub/MCP. Geen parallel onderhoud. Iedere agent downloadt uitsluitend geverifieerde release-assets, maakt lokale code/config-back-up, vervangt zijn vaste softwarebestanden en wacht op succesvolle heartbeat. De onafhankelijke worker op HOME bouwt/controleert de hub en MCP en meldt resultaat achteraf. Jobs en resultaten in dashboard en auditlog. Stop na huidige stap mogelijk. Approvals verlopen na 2 uur voor nog niet gestarte stappen. Mislukking stopt volgende stappen; automatische rollback beperkt tot falende component bij gewone fouten. Eerder geslaagde componenten blijven op nieuwe versie. Een hernieuwde batch van dezelfde versie wordt geweigerd als een agent al die versie heeft; herstel lokaal of maak een hogere patchrelease.

## E. Voorbeeldprompt nadat de repo, signing en agents zijn ingesteld

> Maak in onze private GitHub-repository een nieuwe ontwikkelbranch voor CodePug 1.4.0. Pas de gevraagde functies aan, laat CI testen en bereid een release voor. Gebruik de gereviewde en ondertekende release met exacte manifestchecksum om een centraal releaseplan aan te vragen. Voer niets uit zonder mijn dashboardgoedkeuring. Controleer daarna alle versies en rapporteer afwijkingen.

De GitHub-connector moet de repository kunnen lezen/schrijven; de MCP-catalogus moet `homelab_release_status` en `homelab_request_release` tonen. ChatGPT kan niet automatisch GitHub- of dashboardgoedkeuring geven. De release-signingkeuze kan een extra menselijke goedkeuring vereisen. Zolang de eerste praktijktest niet geslaagd is, is dit een ontwikkelrelease en geen bewezen unattended deployment.
