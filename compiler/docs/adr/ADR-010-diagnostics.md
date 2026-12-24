# ADR-010 — Modèle d'erreurs et de diagnostics

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A1, A2, A7

## Contexte
Le principal consommateur des diagnostics sera un LLM qui corrige son propre programme.

## Problème
Quel format de diagnostic rend la correction fiable ?

## Décision
- Un `Diagnostic` contient un `code` stable (`E_*` pour une erreur, `W_*` pour un avertissement), une `severity`, un `message`, un `span` (fichier, décalages, ligne et colonne à partir de 1), un `hint` optionnel et des emplacements liés (`related`).
- Le catalogue `ptahcad.diagnostics.CODES` liste tous les codes. Un test échoue si le code source émet un code absent du catalogue.
- Un code n'est jamais réutilisé pour un autre sens.
- Le rapport JSON (`ptahcad check --json`) est versionné (`format_version`) et trié de façon déterministe, par fichier, position puis code.
- L'analyse sémantique continue après une erreur, et le type `ERROR` évite les cascades.
- Les statuts de résolution (`SAT`, `UNSAT`, `UNDERCONSTRAINED`, …) seront des valeurs de résultat du jalon 3, distinctes des diagnostics. Aucun code `E_UNSAT_*` n'est exposé tant qu'aucun solveur n'existe.

## Alternatives écartées
Les messages en texte libre (impossibles à exploiter par programme) et les exceptions Python (une seule erreur à la fois, piles d'appel exposées).

## Conséquences
Modifier le texte d'un message est permis. Modifier un code est une rupture de compatibilité.

## Conditions de réévaluation
Si une intégration LSP ou SARIF est demandée : ces formats se dérivent du modèle actuel sans le changer.
