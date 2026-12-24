# ADR-005 — Backend build123d

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A4, A0

## Décision
- `ptahcad.backends.build123d` (extra `cad`, build123d 0.13 sur OpenCascade) réalise le Geometry IR en millimètres, unité usuelle des fichiers STEP et STL.
- Validation mesurée après chaque construction : `is_valid`, nombre de solides, coques fermées, volume, boîte englobante, faces cylindriques analytiques. Volume nul : `E_GEOM_EMPTY` ; plusieurs solides disjoints : `W_GEOM_DISCONNECTED`.
- Export STEP suivi d'un réimport : même boîte, même volume (1e-6 relatif), mêmes faces cylindriques.
- Export STL (déflexion 0,001 mm) suivi d'une vérification d'étanchéité : chaque arête partagée par exactement deux triangles, lue sans bibliothèque tierce. Boîte réimportée comparée à 0,002 mm près.

## Résultats mesurés (cas 1, plaque 40 × 20 × 3 mm, deux trous Ø3)
| Mesure | Valeur |
|---|---|
| Volume B-Rep | 2357,588499177 mm³ ; attendu 40·20·3 − 2π·1,5²·3 = 2357,588499177 mm³ (écart relatif ≈ 3e-16) |
| Boîte | 40 × 20 × 3 mm exactement |
| STEP réimporté | 1 solide, 2 faces cylindriques analytiques, volume identique |
| STL | 1 028 triangles, 0 arête non manifold |
| Déterminisme | STL identique octet pour octet entre deux builds ; STEP identique hors ligne `FILE_NAME` (horodatage) |

## Arguments défavorables
OpenCascade lève des exceptions génériques : elles sont converties en `E_BACKEND_FAILED` sans span plus précis que le nœud racine. Le déterminisme est vérifié pour cette version d'OCCT seulement.
