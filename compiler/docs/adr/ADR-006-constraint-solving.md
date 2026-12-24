# ADR-006 — Résolution des contraintes

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A2, A0

## Décision
- **Constraint IR** (`ptahcad.constraints.program`) : chaque `require`, `prefer`, `minimize`, `maximize` et chaque domaine d'inconnue devient un item avec un identifiant stable (`examples.plate_min_width:require:minimum_margin`, `x:domain:upper`, suffixe `#k` pour une chaîne `a <= x <= b`), son étiquette, sa nature et son span. Les `assert` et les contraintes constantes restent décidés à la compilation (jalon 1).
- **Interface `ConstraintSolver`** : `supports(cir) -> raison | None` et `solve(cir) -> Solution`. Le premier solveur qui accepte le problème le résout ; si aucun ne l'accepte, `E_SOLVER_UNSUPPORTED` liste la raison de chacun. Rien n'est approché en silence.
  - `z3` (extra `solve`) : problèmes **linéaires** à un nombre quelconque d'inconnues, en rationnels exacts. Noyau insatisfaisable minimisé par suppression.
  - `sympy` (extra `symbolic`) : **une seule inconnue**, contraintes polynomiales ou univariées résolubles en forme close, minimum cherché aux bornes et aux points stationnaires.
- **Statuts** : `optimal`, `infeasible` (`E_UNSAT_CONSTRAINTS`, avec les contraintes du conflit minimal et leurs spans), `unbounded` (`E_UNBOUNDED_OBJECTIVE`), `not_attained` (`E_OPTIMUM_NOT_ATTAINED`, optimum sur une inégalité stricte), `underconstrained` (`E_UNDERCONSTRAINED`, avec l'intervalle restant de chaque inconnue). Un problème sous-contraint est une **erreur** : le compilateur ne choisit pas une valeur arbitraire.
- **Objectifs** : lexicographiques, dans l'ordre du source ; chaque optimum est figé avant le suivant. Les `prefer` passent en premier, comme une pénalité Σ poids × écart, l'écart étant mesuré en SI (une préférence en m et une en rad sont donc additionnées telles quelles, à pondérer par l'auteur).
- **Provenance** : pour chaque inconnue, les objectifs puis les contraintes actives (égalité à la solution) qui la mentionnent, avec la ligne source.
- `ptahcad solve` affiche et explique la solution ; `ptahcad build` résout automatiquement les inconnues sans `--set`.

## Résultat mesuré (cas 2)
`width = 41 mm` (exactement `41/1000` m), solveur z3, expliqué par `minimize width` (ligne 17) et `require minimum_margin` actif (ligne 16). `ptahcad build` produit ensuite un solide de 41 × 20 × 3 mm, et son STL.

## Non fait
- SciPy (non linéaire à plusieurs inconnues) : non intégré. Ces problèmes donnent `E_SOLVER_UNSUPPORTED`.
- `min`, `max` et `abs` d'inconnues ne sont pas linéarisés (Z3 saurait les encoder ; à faire si un cas le demande).
