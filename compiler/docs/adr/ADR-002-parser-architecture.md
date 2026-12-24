# ADR-002 — Architecture du parser

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A1, A2

## Contexte
Le brief impose Lark. Le PtahCAD Rust utilisait un parser manuel avec récupération d'erreurs.

## Problème
Quel algorithme Lark utiliser, et comment protéger le compilateur contre des entrées hostiles ou pathologiques ?

## Alternatives
1. Lark Earley : grammaires ambiguës acceptées, mais lent et ambiguïtés silencieuses.
2. Lark LALR(1) avec lexer contextuel.
3. Parser manuel par descente récursive.

## Critères de décision
Détection des ambiguïtés à la construction, performances linéaires, messages « attendu : … », absence de récursion Python sur des entrées profondes.

## Décision
Option 2, Lark 1.x en mode LALR avec `lexer="basic"`, `propagate_positions=True` et `maybe_placeholders=True`. La grammaire est dans `src/ptahcad/syntax/grammar.lark`.
- Les quantités forment un seul token, `NOMBRE` suivi immédiatement d'une unité (`40mm`, `2.7g/cm^3`), avec priorité sur `NUMBER`.
- Le parse tree est converti en AST par un `Transformer`. Les erreurs de construction remontent comme des bugs, pas comme des diagnostics.
- Le parser s'arrête à la première erreur de syntaxe (pas de récupération au jalon 1).
- Limites appliquées avant toute transformation récursive : taille du source (1 Mo), profondeur d'arbre (200), exposant décimal (4 chiffres), nombre de nœuds (200 000). La profondeur est mesurée itérativement.

Le lexer `basic`, et non `contextual`, rend les mots-clés réservés et entiers : `letx` est un nom, pas `let x`. Ce défaut a été trouvé par la vérification A7.

## Arguments favorables
Lark refuse une grammaire LALR en conflit, donc toute ambiguïté est détectée dès sa construction. L'analyse est linéaire. Les terminaux attendus servent aux messages d'erreur.

## Arguments défavorables
Une seule erreur de syntaxe par compilation. Les longues chaînes d'opérateurs (environ 200 termes) sont refusées, alors qu'une grammaire plate les accepterait.

## Conséquences
Le texte `3mm/x` est lu comme l'unité `mm/x`. Le diagnostic `E_UNKNOWN_UNIT` propose alors d'écrire `3mm / x`.

## Conditions de réévaluation
Si les benchmarks LLM montrent qu'obtenir plusieurs erreurs de syntaxe à la fois réduit nettement le nombre d'itérations de correction, ajouter la récupération LALR (`on_error`) de Lark.
