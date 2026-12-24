# Mini bipède : le robot qui marche, calculs déjà faits

![Le bipède marche dans MuJoCo](../../../docs/images/bipede-marche.gif)

[`../mini_bipede.ptah`](../mini_bipede.ptah) décrit un bipède de 15 servos, avec son ordinateur,
sa caméra, ses batteries et sa carte des moteurs. Le compilateur choisit lui-même le servo et le
nombre de batteries, puis dessine toutes les pièces.

Deux calculs sont longs : l'optimisation topologique des 8 pièces entre servos (environ
1 h 20 sur 4 cœurs) et l'apprentissage de la marche par renforcement (une demi-heure sur un GPU
NVIDIA). Leurs résultats sont dans ce dossier, pour essayer le robot sans les refaire :

| Fichier | Ce que c'est | Refait par |
|---|---|---|
| `formes/*_shape.stl` | les 8 pièces optimisées (la droite est l'image de la gauche) | `ptahcad generate` |
| `formes/*_shape.json` | leur volume, leur souplesse et leurs contraintes | `ptahcad generate` |
| `marche/gait.json` | la démarche réglée par évolution, sur processeur | `scripts/walk_biped.py --train` |
| `marche/politique.npz` | le réseau appris depuis la posture debout (1 250 itérations) | `scripts/learn_walk.py train --scratch` |
| `marche/etapes/*.npz` | le même réseau à 14 moments de son apprentissage | idem |

Le réseau est enregistré en tableaux numpy : quelques produits de matrices, sur n'importe quel
ordinateur.

## Essayer

Depuis `compiler/`, avec les extras `cad`, `sim` et `topo` (`uv sync --all-extras`), et pour la
marche `torch`, qui n'est pas une dépendance du compilateur :

```sh
uv pip install torch imageio pillow
D=examples/mini_bipede

# 1. Le robot pour MuJoCo, avec les pièces dessinées (1 à 2 minutes)
uv run ptahcad sim examples/mini_bipede.ptah --out build/robot

# 2. Les pièces optimisées à leur place ; masses et inerties corrigées
uv run python scripts/shape_robot.py build/robot $D/formes build/shaped \
    thigh=limb shin=limb upper_arm=limb

# 3. La démarche réglée, 10 s de marche (et une image, build/walk/marche.png)
uv run python scripts/walk_biped.py build/shaped/robot.xml --gait $D/marche/gait.json --video 10

# 4. La politique apprise, contre la démarche seule : 30 marches difficiles
#    (sols, poussées, masses et batteries tirés au hasard)
uv run python scripts/learn_walk.py test build/shaped/robot.xml $D/marche/gait.json \
    --policy $D/marche/politique.npz --out build/test

# 5. Un film de l'apprentissage (ffmpeg)
uv run python scripts/film_learning.py build/shaped/robot.xml $D/marche/gait.json \
    $D/marche/film.json build/apprentissage.mp4
```

Ce que donne l'étape 4 avec les fichiers de ce dossier (10 s par marche, sans chute) :

| | Marches difficiles réussies | Écart de vitesse | Puissance moyenne |
|---|---|---|---|
| Démarche réglée | 20 sur 30 | 5 mm/s | 15,8 W |
| Politique apprise | **30 sur 30** | 3 mm/s | 10,1 W |

Les pièces optimisées pèsent 342 g, contre 266 g pour les pièces dessinées : elles sont plus lourdes,
mais bien plus rigides. Sur une machine sans écran, ajouter `MUJOCO_GL=egl` (ou `osmesa`) devant les
étapes 3 et 5.

## Tout refaire

```sh
for s in pelvis torso neck head hip limb ankle foot; do
    uv run ptahcad generate examples/mini_bipede.ptah ${s}_shape --out build/shapes
done
uv run python scripts/walk_biped.py build/shaped/robot.xml --train 600 --out build/walk
# Sur une machine avec un GPU NVIDIA, et mjlab installé :
python scripts/learn_walk.py train build/shaped/robot.xml build/walk/gait.json --scratch --out build/learn
```

`scripts/check_shapes.py` cherche les contacts entre pièces sur 39 poses, et
`scripts/check_strength.py` compare une pièce optimisée et la pièce dessinée sous les mêmes efforts.

## La limite

Tout cela est vérifié dans MuJoCo, avec un modèle mesuré du servo, **jamais sur un vrai robot**.
Le réseau a été appris sur une version un peu plus ancienne des pièces et des batteries ; les
résultats ci-dessus sont ceux du robot livré ici, sans nouvel apprentissage.
