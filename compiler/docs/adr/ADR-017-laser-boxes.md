# ADR-017 — Boîtes à découpe laser décrites dans le DSL

- Statut : Remplacé par ADR-022 (les boîtes sont la bibliothèque `stdlib/laser/box.ptah`)
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1

## Contexte
Exemple : une boîte en contreplaqué de 3 mm découpée sur une xTool M2 (couvercle à charnières, fenêtre en plexi, trou pour une poignée imprimée). Un générateur web (`box-generator/index.html`) existait déjà. Le logiciel doit être piloté par le DSL, et que la poignée et la boîte viennent du même fichier.

## Problème
Décrire une boîte à entures et produire des planches SVG prêtes à découper, sans dupliquer les cotes entre la boîte et la poignée.

## Alternatives
1. Déclaration `laser_box` à champs nommés, générateur Python (portage du générateur web).
2. Panneaux décrits un par un avec des esquisses : trop verbeux, et les entures demandent des boucles que le DSL n'a pas.
3. Appeler le générateur JavaScript depuis Python : dépendance à Node, rien à tester côté compilateur.

## Critères de décision
Fichiers identiques au générateur web, une seule source pour la boîte et la poignée, diagnostics catalogués, pas de nouvelle dépendance.

## Décision
Option 1. `laser_box NOM { champ = expr ... }` avec les champs `inner` (requis, dimensions intérieures), `thickness`, `lid_height` (requis), `finger`, `kerf`, `hinges`, `hinge_hole`, `hinge_spacing`, `hinge_offset`, `hinge_height`, `hinge_diameter`, `window_margin`, `window_radius`, `plexi_overlap`, `handle_hole`, `handle_holes`, `handle_spacing`, `sheet`, `gap`, `labels`. Les champs sont typés (Length, Scalar entier, Bool, tuples) et ne dépendent d'aucune inconnue ; ils peuvent utiliser les `param` partagés avec les pièces.

La couche `ptahcad.laser` (même niveau que `ptahcad.sketch`) construit les dix panneaux (fond et couvercle en deux plateaux ouverts), place les pièces sur les planches (placement en bas à gauche, meilleur de 45 ordres déterministes × 2 heuristiques, petites pièces dans la fenêtre), et écrit un SVG par planche (rouge #FF0000 = découpe, bleu = gravure) et un résumé JSON. `ptahcad build` les écrit à côté des STL et STEP (`--format svg`).

## Arguments favorables
- Mesuré : pour une boîte de (210 × 210 × 210 mm intérieur, 3 mm, couvercle 30 mm), les trois planches sont identiques, coordonnée par coordonnée, à celles du générateur web.
- Mesuré : pour trois boîtes différentes, l'aire des panneaux multipliée par l'épaisseur est égale au volume de la coque fermée (à 1e-9 près) : les entures s'emboîtent sans trou ni recouvrement.
- `examples/coffret.ptah` : la tige de la poignée suit `hole_diameter` et sa longueur suit `plywood`.

## Arguments défavorables
- Un seul style de boîte (plateaux à charnières plates) ; les modes ouvert, fermé et charnière vivante du générateur web ne sont pas portés.
- Le placement travaille sur des rectangles englobants, pas sur les formes réelles.

## Conséquences
- 6 codes `E_LASER_*` / `W_LASER_LAYOUT`.
- `laser_box` est un mot réservé ; un nom de boîte n'a pas de valeur dans une expression.

## Conditions de réévaluation
Si d'autres styles de boîte sont demandés, ou si les boîtes doivent dépendre d'inconnues résolues par Z3.
