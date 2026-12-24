# ADR-026 — Placement automatique des composants d'une carte

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
ADR-024 laisse le placement au concepteur : chaque `pcb.put` porte une position écrite à la main. Sur une carte d'essai, le DRC KiCad signalait des recouvrements de courtyard et 85 liaisons à router. Il faut un placement automatique, dans l'onglet Optimisation > Électronique, qui est pour une carte ce que l'optimisation topologique est pour une pièce.

## Problème
Proposer, pour chaque carte, une position et un quart de tour pour les composants mobiles : à l'intérieur du contour, hors des trous et découpes, sans recouvrement sur une même face, avec des liaisons courtes, et écrire le résultat dans le programme sans en faire une donnée cachée.

## Alternatives
1. Exporter vers KiCad et laisser le concepteur placer (pas de placement automatique).
2. Recuit simulé sur les rectangles des corps, longueur des liaisons mesurée par le demi-périmètre de chaque net, puis légalisation sur une grille ; résultat réécrit dans les appels `pcb.put`.
3. Programme en nombres entiers (CP-SAT) sur une grille : optimum prouvé, mais modèle lourd (non-recouvrement de paires, rotations) pour 40 composants et dépendance d'OR-Tools.

## Critères de décision
Placement valide (zéro recouvrement, rien hors du contour) sur une carte d'essai ; gain mesuré sur la longueur des liaisons ; déterministe (même graine, même résultat) ; quelques secondes ; texte du programme seule source de vérité.

## Décision
Alternative 2.
- `pcb.put(..., fixed = true)` garde un composant en place. Les pastilles et points de test (empreintes `TestPoint:`) sont fixes d'office : la mécanique les place (fils, nappe, pastilles de charge).
- `ptahcad.pcb.place` : coût = longueur des liaisons (nets de plus de 6 composants, alimentations et masse, comptés moins : ce seront des plans) + recouvrement (dégagement compris, poids croissant au fil du recuit) + sortie du contour ; mouvements : déplacement, échange de deux composants d'une face, quart de tour. Puis chaque composant est posé sur la grille de 0,05 mm ; ceux qui gênent encore vont à la place libre la moins coûteuse.
- `api.placements` rend, par carte, les positions avant et après, les scores, et le programme avec les nouvelles positions : seuls les appels `pcb.put` dont le désignateur et la position sont écrits en toutes lettres sont modifiés. Une position calculée (paramètre, fonction) reste au concepteur, signalée par `W_PCB_PLACEMENT_NOT_WRITTEN`.
- Studio : `POST /api/place`, onglet Optimisation > Électronique : carte avant et après, liaisons (arbre couvrant de chaque net), tableau des déplacements, bouton « Appliquer au programme ».

## Arguments favorables
- Mesuré sur une carte d'essai (40 composants, 18 fixes) : liaisons de 387 à 166 mm (−57 %), zéro recouvrement, rien hors du contour, en 3 s.
- Le résultat est du texte du programme : il se relit, se versionne et se retouche.

## Arguments défavorables
- Les liaisons sont mesurées entre centres des corps : les pastilles viennent des empreintes KiCad, que le compilateur ne lit pas. C'est un placement de départ pour le routage, pas un placement final.
- Pas de zones interdites autres que trous et découpes, pas de contrainte de hauteur sous la mécanique, pas de règle de découplage (condensateur au plus près de sa broche).
- Le recuit ne prouve pas l'optimum.

## Conséquences
- Les composants se regroupent près des pastilles fixes ; une zone à garder libre se déclare par une découpe ou en fixant des composants.
- Le routage (et les Gerber) reste à faire.

## Conditions de réévaluation
- Lire les pastilles des empreintes KiCad quand elles sont disponibles, pour mesurer les liaisons de pastille à pastille.
- Un besoin de garantie d'optimalité ou de contraintes de placement relatives (« C1 à moins de 1 mm de U1 ») : passer à l'alternative 3.
