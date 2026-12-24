# ADR-024 — Cartes électroniques dans le DSL : bibliothèque `pcb` et bloc `board`

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
Un robot embarque des cartes électroniques. ADR-019 posait la cible JLCPCB sans syntaxe. Un premier prototype ajoutait des blocs natifs `chip`, `board`, `place` et `net`. Rien de spécialisé ne doit être natif : les formes et les assemblages s'écrivent avec des fonctions pures du langage (ADR-022). Le prototype n'a donc pas été fusionné ; cet ADR le remplace.

## Problème
Décrire composants, placements, liaisons et contour d'une carte dans le DSL, voir la carte dans l'assemblage 3D, vérifier ce qui peut l'être à la compilation et écrire les fichiers de fabrication, avec le plus petit noyau natif possible.

## Alternatives
1. Blocs natifs `chip`, `board`, `place`, `net` (premier prototype).
2. Une bibliothèque `stdlib/pcb` en DSL pour tout ce qui se calcule (composants, placements, nets, contour, solide 3D), et un seul bloc natif `board` qui lit ces valeurs et écrit les fichiers, comme `laser_cut` pour les plaques.
3. SKiDL ou atopile pour la netlist, KiCad pour le PCB, le DSL ne donnant que le contour.

## Critères de décision
Rien de spécialisé dans la grammaire hormis la déclaration de fabrication ; erreurs signalées à la ligne ; fichiers relus par KiCad sans retouche ; pas de dépendance lourde obligatoire ; mêmes fichiers que le prototype.

## Décision
Alternative 2.
- Langage : un type `Text` et ses littéraux `"..."` (sur une ligne), comparables par `==` et `!=`, y compris dans un `if` à la compilation. Deux enregistrements dont les champs ont les mêmes noms se joignent dans une liste (les listes de longueurs différentes deviennent `List[T]`). `polygon` accepte un `let`.
- `stdlib/pcb/layout.ptah` : `chip(footprint, pins, body, value, lcsc, mpn, description)` ; `put(chip, ref, at, rotation, side, value)` ; `pin(part, nom)` ; `net(nom, pins)` ; `rectangle(w, h)` ; `solid(outline, thickness, parts, holes, cutouts)`. Une broche est `("GND", "2,9")` : son nom et ses pastilles.
- `stdlib/pcb/parts.ptah` : `package(w, d, h)`, `resistor_0402`, `capacitor_0402`, `led_0402`, `pad`.
- Noyau natif : le bloc `board nom { outline, thickness, layers, holes, cutouts, parts, nets }`. Il lit les enregistrements de `put` et `net`, vérifie désignateurs uniques, broches et composants existants, une broche par net (`E_PCB_*`, `W_PCB_SINGLE_PIN_NET`), puis à la construction le contour, les recouvrements, les numéros LCSC et les broches libres. Il écrit la netlist KiCad (version E), le `.kicad_pcb` (format KiCad 7), la BOM et le CPL JLCPCB, et, si KiCad est installé, remplit les empreintes depuis ses bibliothèques et lance son DRC.
- Le contour est un polygone ; une encoche se dessine dans le contour, une découpe intérieure dans `cutouts`, un trou rond dans `holes`.

## Arguments favorables
- Mesuré sur une carte d'essai : BOM, CPL et nœuds de la netlist identiques au prototype natif ; volumes et boîtes englobantes des deux cartes identiques (235,431 mm³ et 60,787 mm³).
- La grammaire ne gagne qu'un mot réservé (`board`) et les littéraux de texte, utiles ailleurs.
- Les composants d'un projet sont des valeurs : une bibliothèque de puces s'écrit en `.ptah` sans toucher au compilateur.

## Arguments défavorables
- `pcb.pin(u1, "VDD")` est plus verbeux que `u1.VDD` du prototype : un nom de broche est un texte, vérifié par le bloc `board` et non par le typage.
- Une erreur de forme dans un enregistrement fait main (sans `put`) est signalée par le bloc `board`, pas à l'appel.
- La carte doit être nommée deux fois : un `component` pour la 3D (`pcb.solid`) et un `board` pour la fabrication, qui partagent leurs `let`.

## Conséquences
- Le placement optimisé des composants relève du fil d'optimisation : il produira des valeurs `at` et `rotation`, rien d'autre à changer.
- Le routage et les Gerber (kicad-cli) restent à faire. Les numéros LCSC sont à vérifier sur le catalogue JLCPCB avant commande.
- ADR-019 est remplacé pour la description des cartes.

## Conditions de réévaluation
- Des schémas hiérarchiques réutilisés entre cartes (alimentation, capteurs) qui demanderaient des sous-circuits avec leurs nets internes.
- Un besoin de vérifier les noms de broches par le typage (types enregistrement dont les champs sont les broches).
