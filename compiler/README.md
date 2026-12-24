# PtahCAD compiler

Compilateur déclaratif pour la conception paramétrique, mécanique et robotique. Un programme `.ptah` décrit un **ensemble de géométries admissibles** (paramètres, inconnues, contraintes, objectifs), que le compilateur vérifie puis délègue à des solveurs et à des backends CAO.

État actuel : **jalons 0 à 5 terminés** : langage typé avec unités, géométrie build123d (STEP/STL), contraintes (Z3, SymPy), assemblages et cinématique, masses et export MJCF vérifié dans MuJoCo.

```sh
make setup                     # uv sync + hooks pre-commit
uv run ptahcad check examples/plate_min_width.ptah
uv run ptahcad check examples/invalid_units.ptah --json
uv run ptahcad solve examples/plate_min_width.ptah          # width = 41 mm, et pourquoi
uv run ptahcad build examples/two_servo_arm.ptah --out build
uv run ptahcad kinematics examples/hinge.ptah --pose pivot=90deg
uv run ptahcad sim examples/two_servo_arm.ptah --out build/sim
uv run ptahcad generate examples/support_tube.ptah support --out build/shapes   # design génératif
uv run ptahcad firmware examples/demo_board.ptah      # le programme d'une carte, essayé sur une puce simulée
uv run ptahcad check examples/mini_bipede.ptah        # le bipède qui marche, voir examples/mini_bipede/README.md
make check                     # lint, types, architecture, tests et couverture
```

- Langage : [docs/architecture/LANGUAGE.md](docs/architecture/LANGUAGE.md)
- Architecture : [docs/architecture/COMPILER.md](docs/architecture/COMPILER.md)
- Décisions : [docs/adr/](docs/adr/README.md)

Licence : Apache-2.0.
