# ADR-032 : cotes mesurées sur un scan

- Statut : accepté
- Date : 2026-12-23
- Complète : [ADR-030](ADR-030-scanned-objects.md) (objets scannés)

## Contexte
Il faut intégrer des pièces scannées dans les modèles pour créer des coques et des pièces complémentaires à l'imprimante 3D. Il faut des cotes justes à mieux que le jeu d'impression (0,2 mm par côté), pas une enveloppe.

L'ADR-030 donne une enveloppe au voxel (0,2 à 0,5 mm) et prévoyait de la revoir en cas de « besoin de cotes exactes ». Mesuré sur un scan simulé d'une pièce de 78,4 × 52,6 × 28 mm (400 000 triangles, bruit de 0,02 mm, dessous non vu), l'écart est bien plus grand que le voxel : l'enveloppe fait 83,3 × 59,7 × 30,1 mm. Les axes principaux d'une pièce dissymétrique ne sont pas ses faces : elle est rangée de travers, ici de 5°, et son encombrement grandit d'autant.

## Options
1. Voxels plus fins. L'erreur d'alignement et d'échelle reste, la mémoire croît au cube.
2. Un logiciel de rétro-conception externe. Une étape manuelle, hors du langage.
3. Ajuster des plans et des cylindres sur les triangles bruts, et poser l'enveloppe dessus.

## Décision
Option 3, dans `studio_api.services.measure`, appelé par `scan.prepare` :

1. **Faces** : graines tirées au hasard (graine fixe), plan qui réunit le plus d'aire, retiré, et ainsi de suite. Une bande de cylindre paraît plate : elle est écartée parce que la surface continue au-delà avec presque la même pente. L'ajustement (moindres carrés) ignore le bord des faces, que tout scanner arrondit.
2. **Redressement** : la plus grande face devient perpendiculaire à un axe, la plus grande face qui lui est perpendiculaire à un autre.
3. **Trous et bossages** : parmi le reste, les parois parallèles à X, Y ou Z qui tournent d'au moins 200° ; creuses ou pleines selon le côté de la matière.
4. **Échelle** : `known = {x: 78.4}`, une cote prise au pied à coulisse, corrige tout le scan. Selon Z, si le dessous n'a pas été vu, elle donne l'épaisseur. Une cote à plus de 5 % du scan est refusée avec un avertissement.
5. **Enveloppe** : les sommets de la surface réparée sont ramenés sur le scan, et exactement sur les faces et les parois mesurées ; les trous rebouchés par la réparation sont repercés à leur diamètre mesuré.
6. **Bibliothèque** : `<id>_size`, `<id>_faces_x`, `_y`, `_z`, `<id>_bosses`, à côté de `<id>_holes`. Une coque se construit sur ces noms (`examples/coque_piece_scannee.ptah`).

L'onglet Scan montre les cotes, accepte celles mesurées à la main, et reprend les trous verticaux mesurés comme trous de fixation.

## Arguments favorables
Sur le même scan simulé, avec une échelle fausse de 0,04 % et une cote X et l'épaisseur données :

| | Avant | Après | Vrai |
|---|---|---|---|
| Encombrement (mm) | 83,3 × 59,7 × 30,1 | 78,4 × 52,6 × 28,0 | 78,4 × 52,6 × 28,0 |
| Écart moyen à la vraie surface | 0,69 mm | moins de 0,01 mm | 0 |
| Entraxe des trous (mm) | trous rebouchés | 68,20 × 42,60 | 68,2 × 42,6 |
| Diamètre des petits trous (mm) | - | 3,16 à 3,18 | 3,20 |

La coque de l'exemple, tirée de ces seules cotes avec un jeu demandé de 0,2 mm, laisse 0,18 à 0,21 mm autour de la vraie pièce.

## Arguments défavorables
- Ces chiffres viennent d'un scan **simulé** : ils valident le calcul, pas le scanner. Un vrai scan a des défauts que la simulation n'a pas (reflets, zones cachées, distorsion mal corrigée).
- L'erreur affichée est celle de l'ajustement. L'échelle s'y ajoute en proportion de la longueur : sans cote à la main ni repères étalonnés, rien ne la garantit.
- Seuls les cylindres parallèles aux axes sont cherchés, et les faces de moins de (5 % de la longueur)², 4 mm² au moins, sont ignorées. Les formes libres gardent la précision du scan, sans cote.
- Un petit trou ressort trop petit de 0,02 à 0,04 mm, parce que le scan arrondit son bord.
- Le calcul prend environ 20 s pour 400 000 triangles.

## Conditions de réévaluation
- Premier vrai scan d'une pièce mesurée au pied à coulisse : comparer, puis régler la tolérance.
- Besoin de cylindres inclinés, de congés ou de filetages.
