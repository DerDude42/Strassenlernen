# Strassenlernen

Strassennamen lernen – eine Website, um die Straßennamen einer Ortschaft zu lernen.

- Karte der Ortschaft ohne Straßennamen (CARTO- oder Esri-Hintergrundkarte bzw. Luftbild ohne Beschriftung)
- Straße antippen → sie wird hervorgehoben (Verlauf von wo bis wo)
- Aus einer Auswahl den richtigen Straßennamen zuordnen
- Zweiter Modus: Name wird angezeigt, Straße auf der Karte finden
- Ortsnamen werden eingeblendet (aus OpenStreetMap, je nach Zoomstufe), Straßennamen nicht
- Auf Deutschland beschränkt (Kartenausschnitt und Ortssuche)
- Fortschritt wird pro Ortschaft im Browser gespeichert

## Lokale Straßendaten (Baden-Württemberg)

Alle Gemeinden in Baden-Württemberg liegen als Dateien in `daten/bw/` (eine pro Gemeinde, benannt nach dem Gemeindeschlüssel), dazu der Suchindex `daten/index.json` mit Gemeindename, Landkreis, Postleitzahlen und Teilorten. Erzeugt werden sie von der GitHub Action *Straßendaten aktualisieren* (monatlich oder manuell unter „Actions“) aus dem OpenStreetMap-Auszug von Geofabrik, aufbereitet mit `scripts/build_region.py`.

Die Seite sucht zuerst im Index (Gemeinde, Teilort oder PLZ) und lädt nur die passende Datei. Orte außerhalb von Baden-Württemberg werden weiterhin live über die Overpass-API geladen.

Einfach `index.html` im Browser öffnen oder über GitHub Pages aufrufen.

Kartendaten © OpenStreetMap-Mitwirkende (ODbL), Hintergrundkarte © CARTO bzw. Esri, Straßen über die Overpass-API.
