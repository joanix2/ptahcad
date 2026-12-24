# ADR-016 — Esquisses 2D contraintes, SolveSpace en extra facultatif

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1 et A8

## Contexte
Les pièces du jalon 2 ne se décrivent que par primitives et CSG. Une pièce de révolution (la poignée imprimée de la boîte découpée au laser) se décrit naturellement par un profil 2D contraint puis une révolution. Le besoin : des esquisses résolues par SolveSpace. [ADR-011](ADR-011-dependency-licensing.md) avait écarté SolveSpace (GPL-3.0) en attendant un avis juridique.

## Problème
Ajouter `sketch`, `revolve` et `extrude` sans rendre le compilateur GPL par défaut, sans remplacer silencieusement une contrainte, et en gardant le Geometry IR indépendant du solveur.

## Alternatives
1. `python-solvespace` (libslvs, GPLv3+), importé à la demande.
2. Solveur maison sur SciPy (moindres carrés) : permissif, mais diagnostics de redondance et de DDL à réécrire.
3. `planegcs` de FreeCAD (LGPL-2.1) : pas de roue pip maintenue au 2026-12-21 (non mesuré en détail).

## Critères de décision
Exactitude mesurée, diagnostic des contraintes contradictoires et du nombre de DDL, effort, licence.

## Décision
Option 1, **en extra facultatif `sketch`**, jamais requis :
- Syntaxe : `sketch NOM { point p = (x, y)  edge e = line(a, b) | arc(centre, début, fin)  constrain [label] prédicat }`. Les coordonnées des points sont des **estimations initiales** ; seules les contraintes fixent la forme.
- Prédicats : `horizontal`, `vertical`, `parallel`, `perpendicular`, `tangent` (à l'extrémité commune, au moins un arc), `equal`, `on(point, arête)`. Cotes : `distance(a, b)`, `length(ligne)`, `radius(arc)`, `p.x`, `p.y` comparés par `==` à une constante, et `p.x == q.x`.
- `revolve(esquisse, angle)` : x de l'esquisse → X, y → Z, révolution autour de Z, angle dans ]0, 360°]. `extrude(esquisse, hauteur)` : plan XY, vers +Z.
- La couche `ptahcad.sketch` résout entre le typage et l'abaissement ; le Geometry IR reçoit un `Profile` (segments en mètres) et n'importe pas le solveur. import-linter interdit `python_solvespace` dans les couches du langage et de l'IR.
- Sans l'extra, une esquisse donne `E_SKETCH_SOLVER_MISSING` ; le reste du compilateur fonctionne.
- Contradiction : `E_SKETCH_INCONSISTENT` avec les contraintes signalées par SolveSpace ; esquisse sous-contrainte : `W_SKETCH_UNDERCONSTRAINED` avec le nombre de DDL.

## Arguments favorables
- Mesuré : poignée `examples/handle.ptah` à 0 DDL, volume B-Rep 3554,365 mm³ égal à la valeur analytique ; quart de disque révolu, lentille (vesica) et stade extrudés égaux aux formules à 1e-6 près.
- Le solveur identifie les contraintes redondantes ou contradictoires.

## Arguments défavorables
- GPL : un paquet distribué avec l'extra `sketch` installé tombe sous la GPL. Le dépôt reste Apache-2.0 tant que l'extra est facultatif et non distribué conjointement ; **à confirmer par un avis juridique avant toute distribution**.
- La liaison Python n'expose pas tout : point sur arc réalisé par égalité de rayons, tangence via `add_constraint` pour choisir l'extrémité.

## Conséquences
- [ADR-011](ADR-011-dependency-licensing.md) reçoit une ligne `python-solvespace` (extra `sketch`).
- 13 codes `E_SKETCH_*` / `W_SKETCH_*` catalogués.
- Pas encore : cercles complets, congés d'esquisse, plusieurs contours (trous), angles cotés, esquisses paramétrées par des inconnues du solveur Z3.

## Conditions de réévaluation
Avant toute distribution binaire ou commerciale ; si un solveur LGPL ou permissif atteint la même précision sur les tests `tests/integration/test_sketch_build.py`.
