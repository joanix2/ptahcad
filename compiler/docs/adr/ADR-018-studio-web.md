# ADR-018 — Studio web : front Dioxus, API FastAPI, texte source de vérité

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1

## Contexte
Le compilateur (jalons 0 à 6) n'a qu'une interface en ligne de commande. Il faut un studio dans le navigateur : front en Rust avec Dioxus, back en Python avec FastAPI, DSL Lark, esquisses 2D façon FreeCAD résolues par SolveSpace, vue 3D, programmes lisibles sous forme de blocs, et un agent LangGraph/LangChain pour piloter le tout. L'ancienne application egui avait son propre DSL et une CAO par maillage.

## Problème
Offrir plusieurs façons d'éditer (code, blocs, esquisse, agent) sans qu'elles divergent, en gardant toute la sémantique dans le compilateur.

## Alternatives
1. **Texte source de vérité**, toutes les vues sont des projections recalculées par le serveur à partir du texte ; une édition est un remplacement d'intervalle de caractères.
2. Un modèle de document structuré (AST éditable) côté client, sérialisé en texte à la demande.
3. Compiler le compilateur Python en WebAssembly (Pyodide) et tout faire dans le navigateur.

## Critères de décision
Une seule sémantique, pas de perte de commentaires ni de mise en forme, simplicité du client, accès aux solveurs natifs (OpenCascade, SolveSpace, Z3).

## Décision
Option 1.
- L'API est **sans état** : chaque route reçoit le texte du programme et renvoie du JSON. Le navigateur détient le seul exemplaire du document.
- **Blocs** : projection de l'AST non typé ; chaque champ porte l'intervalle `[start, end)` dont il vient. Modifier, supprimer, insérer un bloc = réécrire cet intervalle puis réanalyser. Les commentaires et la mise en forme hors de l'intervalle sont conservés.
- **Esquisses** : le client édite un petit modèle (points, arêtes, contraintes écrites comme prédicats du DSL) ; le serveur le réécrit en bloc `sketch`, le place dans le programme et le fait résoudre par le compilateur. Les positions résolues deviennent les estimations initiales suivantes, ce qui donne le glisser-déposer contraint.
- **3D** : le serveur construit les solides avec le backend build123d du compilateur, exporte en STL, renvoie des maillages indexés en millimètres ; three.js les affiche. Les poses d'assemblage (`/api/pose`) ne reconstruisent pas les solides.
- **Agent** : graphe LangGraph `agent ⇄ outils`, modèle Claude Opus 5.5 par LangChain. Les outils appellent le compilateur (vérifier, résoudre, construire, résoudre une esquisse, lire la référence et les exemples). La réponse propose un programme complet, revérifié par le serveur ; le client ne l'applique qu'à la demande.

## Arguments favorables
- Mesuré : un remplacement d'intervalle puis son inverse redonne le texte à l'octet près (`test_insert_into_a_part_and_delete_again`).
- Mesuré : l'esquisse dessinée à la souris dans le studio, contrainte puis extrudée de 8 mm, donne 4 400 mm³, l'aire du triangle résolu (40 × 27,5 / 2) fois 8.
- Aucune règle du langage n'est dupliquée dans le client Rust.

## Arguments défavorables
- Chaque frappe déclenche une vérification réseau (quelques millisecondes en local ; à surveiller à distance).
- La construction 3D prend 2 à 8 s sur les exemples : elle reste explicite (bouton) plutôt qu'automatique.
- three.js vient d'un CDN (esm.sh) : le studio a besoin d'Internet pour la vue 3D.

## Conséquences
- `backend/` dépend du compilateur par chemin (`compiler/`, installé en mode éditable) avec les extras `cad`, `solve`, `sketch`, `symbolic`.
- L'extra GPL `sketch` est installé par l'API : voir [ADR-016](ADR-016-sketches-solvespace.md) avant toute distribution.

## Conditions de réévaluation
Si la latence de vérification devient gênante (édition distante), ou si les blocs doivent créer des structures que la grammaire ne sait pas exprimer par insertion de texte.
