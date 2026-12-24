# ADR-031 — Texte en relief ou gravé

- Statut : Proposé
- Date : 2026-12-22
- Décideurs : besoin du projet ; relecture A1 en attente

## Contexte
Les chiffres et les lettres étaient dessinés à la main, segment par segment, dans le `.ptah`, mal dessinés et mal espacés, et les fichiers laser n'avaient pas de texte (ADR-021).

## Problème
Écrire des lettres dans un programme, en relief, en creux ou en gravure, avec le même résultat sur tous les ordinateurs.

## Alternatives
1. `Text` de build123d (OCCT), avec une police du système.
2. Lire une police TrueType à la compilation (fontTools).
3. Police à trait unique (Hershey).
4. Contours extraits une fois d'une police libre, livrés dans le paquet en JSON.

## Critères de décision
Même programme, même pièce partout ; IR géométrique inchangé, donc tous les backends suivent ; imprimable (traits pleins) ; pas de dépendance de plus à l'exécution ; compilation rapide.

## Décision
Alternative 4, avec Overpass Bold (licence SIL OFL 1.1, livrée à côté).
- `text(content, size, height) -> Solid` : une ligne, `size` est la hauteur d'une majuscule. L'encre est centrée en x et les majuscules en y : un chiffre posé avec `rotate` et `translate` tombe donc au milieu de sa case.
- Le compilateur abaisse chaque trait en `Extrude` d'un polygone, moins ses trous. Aucun nœud nouveau dans l'IR géométrique.
- `scripts/make_font.py` (fontTools, seulement pour changer de police) fusionne les contours qui se chevauchent et remplace les courbes par des segments à moins d'un millième de la hauteur d'une majuscule.
- Un caractère absent de la police est une erreur (`E_GEOM_GLYPH`), jamais un carré vide. Une ligne sans encre est `E_GEOM_DEGENERATE`.

## Arguments favorables
- L'alternative 1 a été essayée : une police absente est remplacée en silence par une autre (ici FreeSans pour « Overpass »). La pièce dépendrait de l'ordinateur.
- 204 caractères (ASCII, Latin-1, guillemets, flèches, €) pour 95 Ko.
- L'énigme (trois lignes) se construit en 3 s et une molette en 1,6 s. Il a fallu pour cela faire chaque union et chaque différence en un seul booléen et bâtir les polygones d'un coup : avant, 19 s et 5,3 s.

## Arguments défavorables
- Une seule police, une seule graisse.
- Pas de crénage : « AV » est un peu lâche. Invisible à la taille des gravures de la boîte.
- Les courbes sont des segments : un bord de lettre a jusqu'à quelques dizaines de facettes.

## Conséquences
- Les traits font environ 0,2 fois la hauteur : sous 2 mm de hauteur avec une buse de 0,4 mm, ils ne s'impriment plus.

## Conditions de réévaluation
Quand il faudra une autre police, une graisse fine pour la gravure au trait, ou un alphabet non latin.
