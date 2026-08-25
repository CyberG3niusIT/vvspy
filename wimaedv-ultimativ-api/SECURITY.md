# Security / Betriebsgrenzen

Diese Komponente ist für interne WIMAEDV-Nutzung ausgelegt.

- Keine Secrets im Repository ablegen.
- `API_KEY` in `/etc/wimaedv-vvs.env` bzw. Secret-Store halten.
- Im LAN nur hinter Firewall/Reverse Proxy exponieren.
- Der Key wird als `X-API-Key` übertragen; die Live-Map benutzt keinen Query-Token.
- Nur bestätigte öffentliche/read-only VVS-/EFA-Datenquellen werden verwendet.
- Keine Stage-, Test-, Admin- oder Login-Systeme sind Bestandteil des Runtime-Stacks.
- Die einzigen mutierenden Endpunkte verändern lokale History-Daten, niemals Fremdsysteme.
