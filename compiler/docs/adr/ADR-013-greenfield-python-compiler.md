# ADR-013 — Nouveau compilateur Python à côté du PtahCAD Rust

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A0

## Contexte
PtahCAD existe en Rust (environ 24 000 lignes, desktop egui, CAO maillée, SIMP). Le brief cible Lark, SymPy, build123d/OpenCascade et des solveurs Python. Le choix a été de créer un nouveau projet de zéro, l'ancien restant comme référence.

## Problème
Faut-il faire évoluer le dépôt Rust ou démarrer un dépôt séparé ?

## Alternatives
1. Faire évoluer le dépôt Rust (remplacer le parser, ajouter un noyau B-Rep par FFI).
2. Créer un nouveau dépôt Python avec une interface JSON/CLI, le Rust restant intact.
3. Modèle hybride, avec du Python embarqué dans le processus Rust via PyO3.

## Critères de décision
Accès direct à l'écosystème scientifique, non-régression de l'application existante, réversibilité.

## Décision
Option 2. Les deux projets communiquent par fichiers et JSON versionnés, sans liaison binaire.

## Arguments favorables
build123d, SymPy, Z3, SciPy, Pinocchio et MuJoCo s'utilisent sans FFI. Le desktop Rust n'est pas cassé, puisque rien n'y est modifié. La décision est réversible : le compilateur peut aussi servir de service à l'application Rust.

## Arguments défavorables
Deux dialectes `.ptah` coexistent temporairement. La logique de topologie et de rendu Rust n'est pas réutilisée directement.

## Conséquences
L'extension de fichier `.ptah` est conservée. Les exemples Rust deviendront des tests de non-régression du nouveau langage après traduction, au jalon 4.

## Conditions de réévaluation
Au jalon 4, le choix se fait entre trois options : le desktop Rust devient un client du compilateur, le desktop est réécrit, ou les deux restent séparés.
