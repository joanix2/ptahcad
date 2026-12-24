# ADR-019 — Cartes électroniques pour JLCPCB (jalon à venir)

- Statut : Remplacé par [ADR-024](ADR-024-pcb-in-the-dsl.md)
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1 et A8

## Contexte
PtahCAD doit produire trois familles de fichiers de fabrication : impression 3D (STL/STEP, fait), découpe laser (SVG, fait au jalon 6) et **cartes électroniques commandables chez JLCPCB**. Une carte de robot relie des composants déjà présents dans le System IR (servos, contrôleur, alimentation) ; son contour et ses trous de fixation sont de la géométrie que le compilateur sait contraindre.

## Problème
Décrire une carte dans le DSL (composants, empreintes, liaisons électriques, contour, trous) et produire un dossier accepté par JLCPCB : Gerber RS-274X par couche, perçage Excellon, BOM et fichier de placement (CPL) pour l'assemblage.

## Alternatives
1. **Générer un projet KiCad** (schéma et PCB) à partir du DSL, puis laisser KiCad router et exporter (kicad-cli). Bibliothèques d'empreintes et DRC complets ; KiCad doit être installé.
2. Écrire nous-mêmes les Gerber et l'Excellon à partir d'un placement et d'un routage maison (ou de Freerouting). Aucune dépendance lourde, mais DRC et empreintes à refaire.
3. Atopile ou SKiDL comme langage intermédiaire pour la partie électrique, KiCad pour le PCB.

## Critères de décision
Fichiers acceptés par JLCPCB sans retouche, vérification des règles de conception (DRC) explicite, références de pièces JLCPCB (numéros LCSC) dans la BOM, effort, licence.

## Décision proposée (à valider par un prototype)
Option 1, en extra facultatif `pcb` : le DSL déclare `board` (contour contraint, trous liés aux interfaces mécaniques, composants avec numéro LCSC et empreinte KiCad, réseaux) ; le compilateur génère le projet KiCad, lance le DRC et l'export par `kicad-cli`, et signale chaque violation par un diagnostic `E_PCB_*`. Le routage automatique (Freerouting) reste optionnel ; un réseau non routé est une erreur, jamais ignoré en silence.

## Critère d'acceptation du jalon
Une carte de commande pour le bras EXP-001 (deux SG90, un microcontrôleur, une alimentation) dont le dossier Gerber/Excellon/BOM/CPL passe le DRC KiCad et la visionneuse Gerber de JLCPCB, et dont les trous tombent sur les interfaces de fixation de l'assemblage (vérifié par la cinématique).

## Conséquences
- Nouvelle couche `ptahcad.pcb`, interdite d'import dans les couches du langage (import-linter), comme le backend CAO.
- KiCad (GPL) n'est appelé que comme programme externe.

## Conditions de réévaluation
Si `kicad-cli` ne permet pas un export sans interface graphique sur la CI, ou si un outil permissif couvre DRC et Gerber avec la même fiabilité.
