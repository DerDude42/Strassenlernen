# Strassenlernen

Strassennamen lernen – eine Website, um die Straßennamen einer Ortschaft zu lernen.

- Karte der Ortschaft ohne Straßennamen (CARTO- oder Esri-Hintergrundkarte bzw. Luftbild ohne Beschriftung)
- Straße antippen → sie wird hervorgehoben (Verlauf von wo bis wo)
- Aus einer Auswahl den richtigen Straßennamen zuordnen
- Zweiter Modus: Name wird angezeigt, Straße auf der Karte finden
- Ortsnamen werden eingeblendet (aus OpenStreetMap, je nach Zoomstufe), Straßennamen nicht
- Auf Deutschland beschränkt (Kartenausschnitt und Ortssuche)
- Fortschritt wird pro Ortschaft im Browser gespeichert

## Lokale Straßendaten

Für Engstingen liegen die Straßen als Datei in `daten/engstingen.json` (erzeugt von der GitHub Action *Straßendaten aktualisieren*, monatlich oder manuell unter „Actions“). Die Seite nutzt diese Datei statt der Overpass-API; andere Orte werden weiterhin live geladen. Weitere Orte: Eintrag in `daten/index.json` und Abfrage in `.github/workflows/strassendaten.yml` ergänzen.

Einfach `index.html` im Browser öffnen oder über GitHub Pages aufrufen.

Kartendaten © OpenStreetMap-Mitwirkende (ODbL), Hintergrundkarte © CARTO bzw. Esri, Straßen über die Overpass-API.
