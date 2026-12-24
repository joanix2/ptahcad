# ADR-003 — AST non typé puis AST typé

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A1, A2

## Contexte
Le brief sépare explicitement le lexer, le parser, l'AST, l'analyse sémantique et les IR.

## Problème
Annoter l'AST en place, ou produire une seconde structure ?

## Alternatives
1. Champs `type` mutables sur les nœuds de l'AST.
2. Table latérale `id(nœud) → type`.
3. Un AST typé distinct, immuable, produit par l'analyse sémantique.

## Critères de décision
Immutabilité, impossibilité d'oublier un type, sérialisation déterministe, possibilité de construire les IR sans repasser par la syntaxe.

## Décision
Option 3.
- `ptahcad.syntax.ast` : dataclasses gelées qui reflètent ce qui est écrit (noms non résolus, unités en texte).
- `ptahcad.semantic.typed` : dataclasses gelées dont chaque expression porte `type`, `span` et `unknowns` (l'ensemble des inconnues dont elle dépend). Les noms sont résolus en `Symbol` qualifiés (`plate.body`). Les littéraux portent leur valeur SI exacte. Les arguments d'appel sont liés dans l'ordre de la signature, valeurs par défaut comprises.
- Le type `ERROR` absorbe les erreurs en cascade.

## Arguments favorables
Les IR (jalons 2 et 3) se construisent directement depuis l'AST typé. Le champ `unknowns` permet de séparer ce qui est constant de ce qui relève d'un solveur.

## Arguments défavorables
Une partie de la structure est dupliquée entre les deux arbres.

## Conséquences
Les deux arbres ont un format JSON versionné (`AST_FORMAT_VERSION`, `TYPED_FORMAT_VERSION`).

## Conditions de réévaluation
Si l'ajout des constructions d'assemblage rend la duplication coûteuse à maintenir.
