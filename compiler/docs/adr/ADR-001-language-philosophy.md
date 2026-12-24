# ADR-001 — Philosophie du langage

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A0, A1, A2

## Contexte
Un programme PtahCAD décrit un ensemble de géométries admissibles `{G(θ) | θ ∈ D, C(G(θ), θ)}`, et éventuellement un objectif `J`. Il sera surtout écrit par des LLM, qui produisent des programmes plausibles mais souvent faux.

## Problème
Quelle forme de surface du langage rend ces programmes faciles à générer, à vérifier statiquement et à résoudre ?

## Alternatives
1. DSL impératif de type script CAO (CadQuery/OpenSCAD) : séquence d'opérations sur un état.
2. DSL embarqué dans Python : l'utilisateur écrit du Python.
3. DSL déclaratif autonome : déclarations indépendantes de l'ordre, expressions pures, contraintes de première classe.

## Critères de décision
Vérifiabilité statique, sûreté (pas d'exécution de code arbitraire), régularité pour un LLM, possibilité de déléguer à des solveurs, traçabilité des contraintes.

## Décision
Option 3.
- Toute déclaration commence par un mot-clé : `module`, `let`, `param`, `unknown`, `require`, `prefer`, `minimize`, `maximize`, `assert`, `part`, `geometry`. Il n'y a pas de séparateur d'instruction.
- Les déclarations sont indépendantes de l'ordre. Les cycles sont des erreurs (`E_CYCLE`).
- Les valeurs sont immuables. Les fonctions géométriques retournent de nouvelles valeurs logiques.
- `param` désigne une valeur fixée avant résolution, avec un domaine optionnel. `unknown` désigne une variable de décision, et son domaine est recommandé.
- `require` est obligatoire, `prefer` est relaxable avec un poids, `minimize/maximize` sont des objectifs et `assert` une propriété vérifiée. Aucune conversion implicite n'est faite entre ces catégories.
- Les contraintes peuvent porter une étiquette (`require marge: ...`) qui fixe leur identifiant stable.

## Arguments favorables
Le langage peut être analysé sans être exécuté. Un LLM n'a pas d'état à suivre. Les solveurs reçoivent un problème explicite et chaque diagnostic désigne une déclaration précise.

## Arguments défavorables
Le langage est moins expressif qu'un langage généraliste : pas de boucles ni de fonctions utilisateur au jalon 1. Les motifs répétitifs (réseaux de trous) devront attendre des constructions dédiées.

## Conséquences
Les fonctions utilisateur, `component`, `interface`, `assembly` et `joint` seront ajoutées aux jalons 2 à 4, sans rompre la règle « une déclaration commence par un mot-clé ».

## Conditions de réévaluation
Si plus de 20 % des programmes générés par LLM dans les benchmarks échouent à cause de la syntaxe plutôt que de la sémantique.
