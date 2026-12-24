# ADR-036 — Le placement des cartes : un recuit en Rust, exécuté en WebAssembly

- Statut : Proposé
- Date : 2026-12-23
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
ADR-026 place les composants par recuit simulé, en Python. Une carte de robot chargée a 181 composants, 133 liaisons et 57 liaisons dont la broche est libre. Le recuit y laissait 213 croisements sur 461 : trop pour deux couches, donc une carte à quatre couches, plus chère.

## Problème
Ordonner une carte chargée en une à deux minutes, avec assez peu de croisements pour deux couches, sans rien demander de plus à celui qui installe PtahCAD.

## Alternatives
1. Garder Python, et mieux choisir les essais.
2. **Rust compilé en WebAssembly**, livré dans le paquet et exécuté par `wasmtime`.
3. Rust en module natif (PyO3) : un binaire par système et par version de Python.
4. Un placeur existant (OpenROAD, DREAMPlace) : faits pour les puces, pas pour des broches libres ni des pièces à deux pastilles.

## Critères de décision
Essais par seconde ; même résultat sur chaque ordinateur ; aucun outil de compilation chez l'utilisateur ; une seule description de la carte.

## Décision
2. La source est dans `placer/` à la racine du dépôt, le binaire dans `ptahcad/pcb/placer.wasm`.

- `pcb/problem.py` lit la carte et compte ce qu'elle vaut ; `pcb/search.py` la donne au recuit comme une liste de nombres et relit la réponse. Un test vérifie que les deux côtés comptent la même chose, un autre que le binaire vient des sources présentes (somme FNV-1a).
- Le coût : longueur des liaisons, croisements (4 mm chacun), cuivre sous les courants, place laissée aux pistes, distance d'un condensateur à sa broche, recouvrements. Tout est tenu à jour à chaque essai au lieu d'être recalculé.
- Les broches libres changent une à une pendant le recuit, et toutes ensemble de temps en temps : une affectation exacte (méthode hongroise) sur la longueur et les croisements.
- Quatre départs en parallèle, le meilleur est gardé. `--effort` allonge la recherche (0 juge la carte telle qu'elle est, sans rien déplacer), `--heat` conserve plus ou moins le placement de départ, `--seed` change le tirage. `--write` n'écrit jamais un placement moins bon que celui du programme.
- `near` (langage) garde deux broches proches ; `heads` interdit la place des têtes de vis.
- Entre deux pièces : 0,25 mm, ou plus quand les machines de l'usine le demandent pour ces deux boîtiers (`spacing` de `fab`) : 0,4 mm à côté d'un SOIC, 1 mm autour d'un LGA chez JLCPCB.

## Arguments favorables
- Cette carte : 461 croisements au départ, 101 à 119 après 80 s, routée sur deux couches.
- Cent fois plus d'essais que la version Python dans le même temps.
- Trois tirages d'une petite carte finissent sur le même coût, à 0,1 près sur 340.

## Arguments défavorables
- `wasmtime` (Apache-2.0 avec exception LLVM, 51.0) entre dans l'extra `pcb`, avec une bibliothèque de 30 Mo.
- Changer le placeur demande Rust et `make build` dans `placer/`.
- Les croisements comptent des droites entre pastilles, pas des pistes : le routeur a le dernier mot.

## Conséquences
- La chaleur n'est pas dans le coût : deux convertisseurs peuvent se retrouver voisins. L'examen du cuivre le dit.

## Conditions de réévaluation
- Une carte de plus de 400 composants, ou un placement de plus de cinq minutes.
- Un routeur assez rapide pour être appelé pendant la recherche.
