# ADR-011 — Licences des dépendances

- Statut : Accepté, à compléter à chaque ajout de dépendance
- Date : 2026-10-25
- Décideurs : A0, A8

## Contexte
PtahCAD doit rester distribuable, y compris commercialement. Le dépôt est sous licence Apache-2.0.

## Décision
Une dépendance d'exécution n'est acceptée que sous licence permissive (MIT, BSD, Apache-2.0) ou LGPL utilisée en liaison dynamique non modifiée. Toute dépendance GPL ou AGPL exige un ADR dédié.

Licences relevées le 2026-10-25 dans les métadonnées des paquets installés :

| Dépendance | Version | Licence | Usage | Mode |
|---|---|---|---|---|
| lark | 1.3.1 | MIT | parser | exécution, requis |
| sympy | 1.14.0 | BSD | export symbolique, solveur (jalon 3) | extra `symbolic` |
| build123d | 0.13.0 | Apache-2.0 | backend CAO (jalon 2) | extra `cad` |
| cadquery-ocp-novtk | 8.0.1.1.0 | Apache-2.0 (bindings) ; OCCT en LGPL-2.1 avec exception | noyau OpenCascade | transitif de `cad` |
| networkx | 3.7 | BSD-3-Clause | graphes (jalon 4) | pas encore utilisé par le compilateur |
| z3-solver | 5.3.2.0 | MIT | solveur de contraintes (jalon 3) | extra `solve` |
| mujoco | 3.17.0 | Apache-2.0 | simulation (jalon 5) | extra `sim` |
| python-solvespace | 3.0.8 | GPLv3+ | esquisses contraintes (voir ADR-016) | extra `sketch`, facultatif |
| hypothesis | 6.170.9 | MPL-2.0 | tests | dev uniquement |
| ruff, mypy, pytest, pre-commit | — | MIT | qualité | dev |
| coverage, pip-audit | — | Apache-2.0 | qualité | dev |
| import-linter | 2.15 | BSD-2-Clause | contrats d'architecture | dev |
| graphifyy | 0.9.95 | Apache-2.0 | cartographie du code | outil, groupe `tools` |

Points d'attention :
- **SolveSpace / libslvs : GPL-3.0.** Les bindings Python (`python-solvespace`) sont également GPL. La lier dans le processus rendrait la distribution GPL. L'exécuter dans un processus séparé **ne règle pas automatiquement** la question : cela dépend de la nature de la communication et de la distribution conjointe. Elle était écartée tant qu'un avis juridique n'a pas été obtenu ; [ADR-016](ADR-016-sketches-solvespace.md) l'admet comme extra facultatif `sketch`, jamais requis, avec la même réserve avant toute distribution. Alternatives : solveur de contraintes géométriques maison sur SymPy/SciPy, ou `planegcs` de FreeCAD (LGPL-2.1, à vérifier).
- La LGPL d'OCCT impose de permettre le remplacement de la bibliothèque. La distribution par roues pip dynamiques le permet. Un binaire figé (PyInstaller) demanderait une vérification.
- `pip-audit` (`make audit`) ne trouvait aucune vulnérabilité connue au 2026-10-25.

## Conditions de réévaluation
À chaque ajout de dépendance d'exécution, et avant toute première distribution binaire.
