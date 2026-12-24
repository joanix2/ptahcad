# Architecture du compilateur

## Chaîne implémentée (jalons 0 et 1)

| Étape | Module | Entrée → sortie | Invariants |
|---|---|---|---|
| Lexer + parser | `ptahcad.syntax.parser` + `grammar.lark` | `str` → `ParseResult(Program | None, diagnostics)` | Pas d'évaluation. Limites de taille, de profondeur et de nœuds. Première erreur de syntaxe seulement |
| AST | `ptahcad.syntax.ast` | — | Dataclasses gelées, chaque nœud a un `SourceSpan` |
| Analyse sémantique | `ptahcad.semantic.checker` | `Program` → `CheckResult(TypedProgram, diagnostics)` | Ordre libre, détection des cycles, types et dimensions, pas d'erreurs en cascade |
| AST typé | `ptahcad.semantic.typed` | — | Chaque expression a `type`, `span` et `unknowns`. Noms résolus en symboles qualifiés. Arguments liés dans l'ordre de la signature |
| Pliage de constantes | `ptahcad.semantic.evaluate` | `TExpr` → `Fraction | float | bool | tuple | None` | Exact tant que le calcul reste rationnel. Ne plie jamais la géométrie ni une expression qui dépend d'inconnues |
| Vue symbolique | `ptahcad.symbolic` | `TExpr` → expression SymPy, SI exact | Seule couche du noyau qui importe SymPy (extra `symbolic`) |
| API | `ptahcad.api` | `check_source`, `check_file` → `CompileResult` | Rapport JSON versionné et déterministe |
| CLI | `ptahcad.cli` | `ptahcad check/ast/typed/codes` | Codes de sortie : 0 succès, 1 erreur dans le programme, 2 erreur d'entrée-sortie |

Les couches sont imposées par `import-linter` (`pyproject.toml`).

## Interfaces minimales

```python
from ptahcad.api import check_source, check_file, CompileResult

result = check_source(text, "plate.ptah")
result.ok  # aucun diagnostic d'erreur
result.diagnostics  # tuple[Diagnostic], triés
result.typed  # TypedProgram | None
result.report()  # dict JSON, format_version = 1

from ptahcad.symbolic import to_sympy

to_sympy(result.typed.constraints[0].expr, result.typed)  # width/2 - 33/2000 >= 1/250
```

## Chaîne cible (jalons 2 à 5, non implémentée)

```
TypedProgram ──► System IR ─┬─ Geometry IR   (M2)  ──► backends/build123d ──► STEP / STL
                            ├─ Constraint IR (M3)  ──► solvers/ (SymPy, puis Z3 et SciPy) ──► ResolvedModel
                            ├─ Assembly IR   (M4)
                            ├─ Kinematic IR  (M4)
                            └─ Actuation/Sensor IR (M5)
```

Règles prévues :
- Le Geometry IR est un arbre d'expressions analytiques (`Box`, `Cylinder`, `Difference`, `Translate`…) construit depuis l'AST typé après substitution des inconnues résolues. build123d n'est importé que dans `ptahcad.backends.build123d`.
- Le Constraint IR reprend l'identifiant stable et le span de chaque contrainte (`TConstraint.id`, `.span`). Les solveurs annoncent leurs capacités et retournent des statuts non interchangeables.
- Le graphe canonique d'assemblage et de cinématique est fait de dataclasses typées. NetworkX n'est qu'une vue d'analyse.
