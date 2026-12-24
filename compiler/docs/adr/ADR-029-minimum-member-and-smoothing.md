# ADR-029 — Épaisseur minimale imprimable et surfaces lisses des pièces générées

- Statut : Proposé
- Date : 2026-12-22
- Décideurs : besoin du projet ; relecture A1 en attente

## Contexte
Les pièces de `generate` (ADR-020, ADR-023) avaient des endroits trop fins et des surfaces en marches d'escalier. `min_member` ne réglait que le rayon du filtre de sensibilité : il évitait le damier, sans garantir aucune épaisseur. La limite doit soit celle de l'impression (la buse) et, pour la forme, « un lissage pour le moment » ; les super-primitives (SuperFit) restent un ticket (TOPO-002).

## Problème
Garantir qu'aucun brin, voile ou nervure de la pièce n'est plus fin que ce que l'imprimante sait faire, et livrer un maillage lisse qui garde le volume, donc la masse et la raideur, calculés sur les voxels.

## Alternatives
1. Épaississement dans la boucle BESO, à chaque itération.
2. SIMP avec projection de Heaviside (Guest) : une longueur d'échelle minimale venant de la formulation.
3. BESO inchangé, puis mesure de l'épaisseur sur l'axe médian et épaississement des seuls voxels trop fins, en fin d'optimisation ; filtre de rayon `min_member`.
4. Super-primitives ou poutres sur le squelette (TOPO-002).

## Critères de décision
Épaisseur garantie et mesurée ; pas de perte de raideur ni de temps notable ; volume du maillage égal à celui des voxels ; rien de neuf à écrire dans le `.ptah` quand la buse est la courante.

## Décision
Alternative 3.
- **Mesure** : distance au vide (EDT) sur une grille deux fois plus fine ; sur l'axe médian (maxima locaux), l'épaisseur vaut `(2d − 1)/2` voxels. Un voxel est fin quand cette épaisseur est en dessous de `min_member` moins un demi-voxel.
- **Épaississement** : chaque voxel fin de l'axe médian est dilaté par une boule de diamètre `min_member`, dans le domaine, jusqu'à quatre passes, symétrie respectée. Les voxels qui restent fins (le domaine ou un `avoid` ne laisse pas la place) sont comptés et signalés.
- **Valeurs** : nouveau champ `nozzle` (0,4 mm par défaut). Sans `min_member`, l'épaisseur minimale vaut 5 × `nozzle` (cinq lignes de dépôt, soit 2 mm), jamais moins de deux voxels. Le rayon du filtre est `min_member`.
- **Surface** : champ de distance signé sur une grille deux fois plus fine, flou gaussien de 0,8 voxel, marching cubes au niveau qui conserve le volume, quatre passes de Taubin. L'aperçu en direct garde la surface en voxels.
- Le studio affiche l'épaisseur mini, la buse et les voxels ajoutés.

## Arguments favorables
- Mesuré sur la console (cantilever 60 × 20 × 20, 12 %) : sans contrainte, des centaines de voxels sous deux voxels d'épaisseur ; avec `min_member` 4 voxels, moins de 5 % de l'axe médian reste fin, volume final 0,124 pour 0,12 visé.
- Support de tube, `min_member` 6 mm : compliance 7,73 contre 7,83 sans, aucun voxel fin.
- Surface d'une sphère : volume à 3 %, aire à 5 %. Hanche du bipède (voxel 1,5 mm) : 13 446 mm³ en voxels, 13 548 mm³ maillés (13 306 avant).
- SIMP + Heaviside, essayé sur la console : 72 s contre 17 s, compliance 0,82 contre 0,72, pas convergé en 200 itérations. Abandonné.

## Arguments défavorables
- L'épaississement après la boucle ajoute un peu de matière que BESO n'a pas choisie ; la fraction finale dépasse légèrement la cible.
- Une épaisseur de deux voxels reste grossière quand le voxel est gros (1,5 mm donne 3 mm au mieux).
- Le lissage arrondit les angles vifs : les surfaces d'appui gardent leur forme grâce à `keep`, pas grâce au lissage.

## Conséquences
- `Problem.min_member`, `Outcome.thickened`, `Outcome.thin_left` ; statistiques `nozzle_mm`, `min_member_mm`, `thickened_voxels`, `thin_voxels_left` ; deux avertissements.
- Un défaut corrigé au passage : `min_member` sans unité de défaut donnait un filtre de 1,5 voxel et non 3.
- Un voxel de charge isolé du reste (bord du domaine) est retiré avant le contrôle de connexité : il faisait échouer le support de tube.

## Conditions de réévaluation
Quand les super-primitives ou les poutres (TOPO-002) seront prototypées ; si l'impression montre que 5 lignes de buse sont trop ou pas assez.
