# ADR-022 — Fonctions pures, listes à la compilation et bibliothèque standard en DSL

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : besoin du projet, en attente de relecture A1

## Contexte
Le besoin : la fonction qui dessine des boîtes ne doit pas être native ; le langage doit permettre de la recréer, avec des esquisses procédurales assemblées par des fonctions pures, dans un langage fonctionnel et déclaratif.

`laser_box` (ADR-017) était un bloc natif : 640 lignes de Python (`laser/model.py`) traduites du générateur web. `fingers` était un builtin propre à une pièce, et d'autres formes natives s'ajoutaient.

## Problème
Quelles constructions minimales faut-il au langage pour écrire ces formes en DSL, sans perdre la vérification statique ni la terminaison ?

## Alternatives
1. Garder des blocs natifs et en ajouter un par famille de pièces.
2. Un langage complet : fonctions récursives, valeurs calculées à l'exécution, géométrie 2D booléenne.
3. Des fonctions pures, non récursives, développées à la compilation ; des listes dont la taille est connue à la compilation ; des profils 2D comme valeurs ; une bibliothèque standard écrite en `.ptah`.

## Critères de décision
Terminaison garantie et bornée ; diagnostics à la ligne ; aucun changement des étages après la sémantique (IR géométrique, backends) ; la boîte doit être exprimable et donner les mêmes panneaux qu'avant.

## Décision
Alternative 3 :
- `fn nom(p: T = défaut, …) -> R = expr` ou `{ let …  return expr }`. La fonction ne voit que ses paramètres, ses `let`, les fonctions de son module et les intégrées. Un appel est développé à la compilation (substitution des arguments typés) ; la récursion est refusée (`E_RECURSION`) et le nombre de développements est borné (`E_LIMIT_EXPANSION`, 200 000).
- `[e for x in xs if c]`, `range`, `len`, `concat`, `flatten`, `reverse`, `sum`, `xs[i]`, `if c then a else b`, `and`, `or`, `not` : évalués à la compilation, donc indépendants des inconnues (`E_NOT_CONSTANT`). Seule la branche choisie d'un `if` est vérifiée.
- Enregistrements `{a = …}` et `r.a` ; alias `type Run = (Length, Length, Length, Length)` ; `List[T]` dans les annotations.
- `Profile` : `polygon(points)`, `rect`, `circle` ; `extrude`/`revolve` les acceptent ; `place(solid, origin, x_axis, y_axis)` pose un solide dans un repère.
- `import a.b [as n]` charge `ptahcad/stdlib/a/b.ptah` (seulement `fn`, `type`, `import`).
- `laser_box` et `fingers` sont retirés : `stdlib/laser/joints.ptah` et `stdlib/laser/box.ptah` les remplacent. `laser_cut` reste une déclaration de fabrication (des solides plats vers des planches) et accepte un enregistrement de solides (`parts = boite.plates`).

## Arguments favorables
- Mesuré : sur 26 combinaisons (5 couvercles × 3 prises × fenêtre ou non, et 3 mm / 4,9 mm), chaque panneau de `laser.box` a le même contour, les mêmes trous, la même fenêtre et les mêmes fentes que l'ancien modèle Python (`tests/unit/test_laser_library.py`, l'ancien modèle sert d'oracle dans `tests/oracle/`). Un premier balayage de 144 cas l'avait déjà montré avant l'ajout de `unpinch`.
- Les étages suivants ne changent pas : un appel développé est une expression typée ordinaire.
- La terminaison est garantie : pas de récursion, compréhensions sur des listes finies, budget de développement.

## Arguments défavorables
- Les corps de fonctions ne sont vérifiés que là où elles sont appelées (comme des modèles C++) : une fonction jamais appelée n'est pas vérifiée.
- Le développement coûte : environ 0,3 à 0,5 s pour une boîte (des milliers de points évalués en rationnels exacts).
- Les coins t × t que le générateur web laissait attachés par un seul sommet sont retirés (`joints.unpinch`) : aucun noyau CAO n'accepte un tel contour, et la pièce tombe à la découpe.
- Les fentes d'une charnière souple deviennent des fentes de `slit_width` (0,3 mm), découpées comme des trous, et non plus des traits ouverts.
- Les avertissements de conception de l'ancien modèle (charnières trop proches, couvercle trop bas…) ne sont pas encore portés : il faudrait des assertions dans les bibliothèques.

## Conséquences
- Les nouvelles pièces (engrenages, crémaillère, cartes) s'écrivent en `.ptah` dans `stdlib/`, pas en Python.
- Les mots `fn`, `return`, `import`, `as`, `type`, `if`, `then`, `else`, `for`, `and`, `or`, `not` sont réservés ; `rect`, `circle`, `polygon`, `range`, `len`, `sum`, `mod`, `floor`, `ceil`, `round`, `place`… deviennent des noms intégrés.
- ADR-017 est remplacé pour la description des boîtes.

## Conditions de réévaluation
- Une forme utile qui ne s'écrit pas sans récursion ou sans valeur dépendant d'une inconnue.
- Un temps de compilation gênant dans le studio (au-delà de 2 s) : mémoïser le développement par arguments.
- Des opérations 2D booléennes (union de profils, contours multiples) demandées par deux exemples réels.
