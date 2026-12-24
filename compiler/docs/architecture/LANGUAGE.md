# Le langage PtahCAD : référence du jalon 1

Ce document décrit **ce qui est implémenté**. Toute construction non listée ici est refusée par le parser ou l'analyseur avec un diagnostic.

## Exemple

```text
module examples.plate_min_width

param spacing: Length = 30mm
param hole_diameter: Length = 3mm
param margin: Length = 4mm
unknown width: Length in [20mm, 100mm]

let edge_margin = width / 2 - (spacing / 2 + hole_diameter / 2)
require minimum_margin: edge_margin >= margin
minimize width

part plate {
    let hole = cylinder(radius = hole_diameter / 2, height = 3mm)
    geometry = difference(
        box(width, 20mm, 3mm),
        translate(hole, (-spacing / 2, 0mm, 0mm)),
        translate(hole, (spacing / 2, 0mm, 0mm))
    )
}
```

## Lexique

- Les espaces et les retours à la ligne sont libres. Il n'y a **pas de `;`**.
- Commentaires : `// ligne` et `/* bloc */`.
- Les mots-clés (`module let param unknown in require prefer minimize maximize assert weight part geometry assembly joint cable true false`, …) sont réservés et ne peuvent pas servir de noms.
- Nombres décimaux exacts : `3`, `0.1`, `2.5e-3`, `1e3`. Ils sont stockés en rationnels, donc `0.1` vaut exactement 1/10. L'exposant décimal est limité à 4 chiffres (`E_SYNTAX_INVALID_NUMBER`).
- Les quantités s'écrivent sans espace entre le nombre et l'unité : `40mm`, `90deg`, `2.7g/cm^3`, `3mm^2` (soit 3 mm², pas (3 mm)²). `1mm^0.5` est une puissance de `1mm`.
  `40 mm` est une erreur de syntaxe, avec une suggestion. `3mm/x` est lu comme l'unité `mm/x` : écrire `3mm / x`.
- Unités : `m cm mm um µm km in`, `kg g mg`, `s ms min`, `rad deg`, `N mN kN`, `Nm Ncm mNm`, `Pa kPa MPa GPa`, et pour l'électronique `A mA uA nA`, `V mV kV`, `ohm mohm kohm Mohm` (ou `Ω kΩ MΩ`), `F uF nF pF`, `H mH uH nH`, `W mW uW`, `C mAh Ah`, `Hz kHz MHz`, `us ns h`. Unité composée : `atome[^n]` suivi éventuellement de `/atome[^n]`.

## Déclarations (ordre libre)

| Forme | Sens |
|---|---|
| `module a.b` | Nom du module, optionnel, en tête de fichier |
| `param n: Type = expr [in [lo, hi]]` | Valeur fixée avant résolution. Ne peut dépendre d'aucune inconnue |
| `unknown n: Type [in [lo, hi]]` | Variable de décision. Bornes constantes |
| `let n [: Type] = expr` | Nom pour une expression ; peut dépendre d'inconnues |
| `require [label:] cond` | Contrainte obligatoire |
| `prefer [label:] cond [weight w]` | Préférence relaxable ; `w` est une constante sans dimension, strictement positive |
| `minimize [label:] expr` / `maximize ...` | Objectif sur une quantité |
| `assert [label:] cond` | Propriété vérifiée. Évaluée à la compilation si elle est constante, sinon reportée après résolution |
| `part n { let… require… geometry = expr }` | Pièce : noms locaux, contraintes locales et exactement une `geometry` de type `Solid` |

Les noms locaux d'une pièce ne masquent jamais un nom du module. Deux pièces peuvent réutiliser le même nom local.

## Types

`Scalar`, `Length`, `Area`, `Volume`, `Mass`, `Angle`, `Time`, `Force`, `Torque`, `Pressure`, `Density` (types dimensionnels), plus `Bool`, `Solid` et `Profile` (contour plan fermé). Les n-uplets `(a, b, c)`, les listes `[a, b]` et les enregistrements `{a = 1mm, b = 2mm}` existent comme valeurs. Dans une annotation : `List[T]` (liste de longueur quelconque), `(T1, T2)` (n-uplet) ou un alias déclaré par `type`. `param` et `unknown` n'acceptent que des types dimensionnels.

## Expressions et priorités

De la plus lâche à la plus serrée : `if c then a else b`, `or`, `and`, `not`, comparaisons (`<`, `<=`, `>`, `>=`, `==`, `!=`, en chaîne monotone : `0mm < w <= 10mm`), `+ -`, `* /`, `+x -x` unaires, `^` associatif à droite. `-x^2` vaut `-(x^2)`.

Unités électriques ([ADR-025](../adr/ADR-025-circuit-simulation.md)) : types `Voltage`, `Current`, `Resistance`, `Capacitance`, `Inductance`, `Power`, `Charge`, `Frequency` et `Energy` (`J`, `Wh`). Un watt est un couple par une vitesse angulaire : `Energy` et `Torque` sont le même type.

Règles d'unités : `+`, `-` et les comparaisons exigent la même dimension. `*` et `/` composent les dimensions. `x ^ e` exige un `e` sans dimension. Si `x` a une dimension, `e` doit être écrit avec des littéraux numériques (`x^2`, `x^(1/2)`), pas avec un nom, pour que la dimension ne dépende pas de la valeur d'un paramètre.

Comparaisons de constantes : exactes entre rationnels, avec une tolérance relative de 1e-12 dès qu'un flottant intervient (π, degrés, trigonométrie). Aucune tolérance absolue n'est appliquée.

Les retours à la ligne ne terminent pas une expression : `let y = x` suivi d'une ligne `(1)` se lit `x(1)`.

## Fonctions intégrées

| Fonction | Signature |
|---|---|
| `box(width, depth, height)` | `Length × 3 → Solid`, centré sur l'origine |
| `cylinder(radius, height)` | axe +Z, centré sur l'origine |
| `sphere(radius)` | centrée sur l'origine |
| `union(s1, s2, …)`, `intersection(...)` | au moins 1 solide ; une seule liste `union(solides)` est dépliée |
| `difference(base, outil1, …)` | outils facultatifs, ou une liste `difference(base, outils)` |
| `place(shape, origin, x_axis, y_axis)` | repère : X de la forme selon `x_axis`, Y selon `y_axis` (rendu orthogonal), Z selon leur produit vectoriel, origine en `origin` |
| `polygon(points)` | `List[(Length, Length)] → Profile`, au moins 3 sommets, dans l'ordre |
| `rect(width, depth)`, `circle(radius)` | `Profile` centré sur l'origine |
| `extrude(profile, height, scale = 1)`, `revolve(profile, angle)` | `profile` : une esquisse ou un `Profile` ; avec `scale`, le dessus est le profil mis à l'échelle autour de l'origine de son plan (tronc : chaque arête file vers un même point) |
| `text(content, size, height)` | `(Text, Length, Length) → Solid` : une ligne de lettres en relief sur le plan XY, de z = 0 à `height` ; `size` est la hauteur d'une majuscule. L'encre est centrée en x, les majuscules en y. À soustraire pour creuser, à donner à `engrave` pour graver ([ADR-031](../adr/ADR-031-text.md)) |
| `floor`, `ceil`, `round` | `Scalar → Scalar` (`round` : demi vers l'extérieur) |
| `mod(a, b)` | même dimension, reste du signe de `b` |
| `translate(shape, offset)` | `offset : (Length, Length, Length)` |
| `rotate(shape, angle, axis = Z)` | `axis : (Scalar, Scalar, Scalar)`, main droite |
| `min`, `max` | au moins 2 quantités de même dimension |
| `abs`, `sqrt` | `sqrt` divise les exposants par 2 |
| `sin`, `cos`, `tan` | `Angle → Scalar` |
| `atan2(y, x)` | même dimension, résultat `Angle` |
| `asin(x)`, `acos(x)` | `Scalar → Angle`, `E_MATH_DOMAIN` hors de [-1, 1] |

Constantes : `pi`, `X`, `Y`, `Z` (vecteurs unitaires), `ORIGIN` (`(0mm, 0mm, 0mm)`).
Les arguments s'écrivent en position ou par nom (`radius = 3mm`). Une fois qu'un argument nommé apparaît, les suivants doivent l'être aussi.

Listes, calculées à la compilation : `range(n)`, `range(a, b)`, `len(xs)`, `concat(xs, ys, …)`, `flatten(xss)`, `reverse(xs)`, `sum(xs)`, `xs[i]` (indice constant, `-1` pour le dernier).

Depuis le jalon 2, `ptahcad build` construit la géométrie des parties (build123d) ; depuis le jalon 3, il résout d'abord les inconnues (`ptahcad solve`).

## Composants, interfaces et assemblages (jalon 4)

```text
component sg90 {                       // acheté : la géométrie est une enveloppe facultative
    geometry = translate(box(22.5mm, 12.2mm, 22.7mm), (0mm, 0mm, 11.35mm))
    interface mount = mount(axis = (0, 0, -1))
    interface shaft = output(origin = (5.35mm, 0mm, 26.7mm))
}
part link { ...  interface bore = bore(axis = (0, 0, -1)) }

assembly arm {
    instance base = sg90
    instance l1 = link
    ground base.mount
    joint shoulder = revolute(base.shaft, l1.bore, (-90deg, 90deg))
}
```

- `interface NOM = genre(origin = (x, y, z), axis = (ax, ay, az))` dans une `part` ou un `component`. Genres : `mount`, `shaft`, `output` (arbre moteur : il actionne la liaison qui l'utilise), `bore`, `rail`, `carriage`. `origin` vaut `ORIGIN` et `axis` vaut `Z` par défaut. L'axe est l'axe Z **sortant** de l'interface ; il peut dépendre d'inconnues résolues.
- `joint NOM = fixed(parent, enfant)`, `revolute(parent, enfant, (min, max))` (angles) ou `prismatic(parent, enfant, (min, max))` (longueurs). Une liaison met les deux repères face à face ; les limites doivent contenir 0 (la position de repos).
- `xaxis = (x, y, z)` (facultatif) fixe l'axe X du repère d'une interface ; sans lui, le repère est la rotation la plus courte de +Z vers `axis`. Utile pour poser plusieurs fois la même pièce autour d'un axe. `E_INTERFACE_XAXIS` s'il est nul ou parallèle à `axis`.
- Liaisons couplées (engrenage, crémaillère, courroie) : `joint b = revolute(p, e, (min, max), follows = a, ratio = r)` donne à `b` la coordonnée `r × a`. `r` est sans dimension entre deux liaisons du même genre, une `Length / Angle` pour une glissière qui suit une rotation (`ratio = R / 1rad`), etc. Une liaison couplée n'ajoute pas de degré de liberté, ne se pose pas directement (`E_IR_POSE_COUPLED`) et ses limites sont vérifiées sur la valeur déduite. Le studio n'en montre pas le curseur ; MuJoCo reçoit une contrainte `<equality><joint …>`. Diagnostics : `E_ASM_COUPLING`, `E_IR_COUPLING`.
- Sous-assemblages : `instance jambe = module`, où `module` est un autre `assembly`, en recopie les instances, liaisons et câbles sous le préfixe `jambe.` (`jambe.a`, `jambe.hinge`). On s'y branche par `jambe.a.front`. Le `ground` du sous-assemblage est ignoré : il est placé par la liaison qui le relie. Un assemblage qui se contient lui-même : `E_ASM_CYCLE`.
- `fixed(parent, enfant, turn = 90deg)` tourne l'enfant d'un angle constant autour de l'axe commun des deux interfaces, pour poser la même brique dans une autre orientation sans nouvelle interface. Un `turn` qui n'est pas un angle constant : `E_ASM_JOINT_TURN`.
- Aucune position n'est écrite dans un assemblage : chaque instance est placée par ses liaisons, depuis l'interface `ground`.
- Les noms d'interfaces, d'instances et de liaisons ont chacun leur espace de noms. `instance.interface` n'est valide que dans `ground`, `joint` et `cable`.

### Câblage ([ADR-028](../adr/ADR-028-wiring.md))

```text
component motor {
    ...
    interface bus = pcb.plug(["GND", "V", "DATA"], chained = true, current = 80mA)
}
assembly robot {
    ...
    cable left_leg = [carte.J2, motor_hip.bus, motor_knee.bus]
    cable supply = [carte.J7, computer.power]
}
```

- `interface NOM = pcb.plug(contacts, chained, current)` : ce sur quoi un composant se branche. `contacts` dans l'ordre des broches ; `chained` si la fiche repart vers le composant suivant (un bus) ; `current` consommé en continu.
- `cable NOM = [carte.CONNECTEUR, instance.fiche, ...]` : les bouts, dans l'ordre du fil. Un bout est un connecteur d'un bloc `board` ou une fiche d'une instance.
- Erreurs dès `ptahcad check` : une fiche sur aucun câble (`E_PLUG_UNCONNECTED`, avec les noms et les connecteurs libres), une fiche ou un connecteur sur deux câbles (`E_CABLE_TWICE`), un moteur qui entraîne une liaison sans avoir de fiche (`E_PLUG_MISSING`), des contacts différents ou dans un autre ordre (`E_CABLE_CONTACTS`), un contact relié à rien sur la carte (`E_CABLE_NO_NET`), une fiche simple au milieu d'une chaîne (`E_CABLE_CHAIN`), plus de courant que le connecteur n'en porte (`E_CABLE_CURRENT`, champ `rating` de `pcb.chip`). Avertissements : un connecteur du bon type resté libre (`W_CONNECTOR_FREE`), un programme qui a une carte et des moteurs mais aucun câble (`W_WIRING_MISSING`).
- `ptahcad wiring FICHIER` écrit la liste des câbles et l'adresse à donner à chaque composant d'un bus (son rang sur le câble).
- `ptahcad kinematics FICHIER [--pose j=30deg]` affiche le graphe (corps rigides, liaisons, DDL, qui actionne quoi) et les repères de chaque interface. `ptahcad build` exporte aussi `<assemblage>.step` et cherche les interférences au repos et à chaque limite de chaque liaison.

## Matériaux et simulation (jalon 5)

```text
component sg90 { material = lumped(9g)  ... }   // masse catalogue, répartie dans l'enveloppe
part link1 { material = PLA  ... }               // densité nominale pleine (1240 kg/m^3)
part bracket { material = density(2.7g/cm^3)  ... }
```

- `material = ...` est facultatif, au plus une fois par partie, et ne dépend d'aucune inconnue. Constantes : `PLA`, `PETG`, `ABS`, `ALUMINIUM`. `density(d)` attend une densité, `lumped(m)` une masse. Un composant `lumped` sans géométrie devient une masse ponctuelle (avertissement).
- `ptahcad sim FICHIER` exporte chaque assemblage en MJCF avec ses maillages, puis le vérifie dans MuJoCo (poses, masse, stabilité). Les liaisons qui utilisent une interface `output` reçoivent un actionneur de position (`--kp`, `--kv`).

## Esquisses, révolution et extrusion (jalon 6)

```text
sketch knob_profile {
    point o = (0mm, 0mm)            // estimation initiale, pas une contrainte
    point a = (10mm, 0mm)
    point b = (10mm, 5mm)
    edge base = line(o, a)
    edge round = arc(c, a, b)       // centre, début, fin (sens trigonométrique)
    constrain o.x == 0mm
    constrain horizontal(base)
    constrain tangent(base, round)
    constrain radius(round) == 5mm
    ...
}
part knob { geometry = revolve(knob_profile, 360deg) }
```

- Il faut l'extra `sketch` (`uv sync --extra sketch`, SolveSpace, GPLv3+ : voir [ADR-016](../adr/ADR-016-sketches-solvespace.md)). Sans lui : `E_SKETCH_SOLVER_MISSING`.
- Prédicats : `horizontal(e)`, `vertical(e)`, `parallel(a, b)`, `perpendicular(a, b)`, `tangent(a, b)` (à l'extrémité commune, au moins un arc), `equal(a, b)`, `on(point, arête)`. Cotes, comparées par `==` à une constante : `distance(a, b)`, `length(ligne)`, `radius(arc)`, `p.x`, `p.y` ; et `p.x == q.x`, `p.y == q.y`.
- Les arêtes doivent former un contour fermé unique (`E_SKETCH_OPEN_PROFILE`). Un profil révolu reste du côté x ≥ 0 (`E_SKETCH_CROSSES_AXIS`).
- `revolve(esquisse, angle)` : x → X, y → Z, autour de Z, angle dans ]0, 360°]. `extrude(esquisse, hauteur)` : plan XY, vers +Z.
- Les noms de l'esquisse (points, arêtes, `let`) sont locaux ; ils ne peuvent pas masquer un nom global ni un prédicat.

## Fonctions, compréhensions et bibliothèques

```text
import laser.joints                   // stdlib/laser/joints.ptah, nommée `joints`
import laser.box as boites            // ou un autre nom

type Point = (Length, Length)

fn carre(c: Length) -> List[Point] = [(0mm, 0mm), (c, 0mm), (c, c), (0mm, c)]

fn rangee(n: Scalar, pas: Length, r: Length = 2mm) -> Solid {
    let trous = [translate(cylinder(r, 10mm), (i * pas, 0mm, 0mm)) for i in range(n)]
    return union(trous)
}

let pairs = [i for i in range(10) if mod(i, 2) == 0]
let cote = if len(pairs) > 3 then 20mm else 10mm
let plaque = extrude(polygon(carre(cote)), 3mm)
let tout = {plaque = plaque, trous = rangee(3, 6mm)}
part p { geometry = difference(tout.plaque, tout.trous) }
```

- Une fonction est pure et typée : elle ne voit que ses paramètres, ses `let`, les autres fonctions de son module et les fonctions intégrées, jamais les `param` du programme (on les passe en argument). Un paramètre sans annotation accepte n'importe quelle valeur.
- Une fonction est développée là où elle est appelée ; la récursion est refusée (`E_RECURSION`) : on itère avec une compréhension. Le développement est borné (`E_LIMIT_EXPANSION`).
- `if`, `and`, `or`, `not`, `range`, les indices et le filtre d'une compréhension se calculent à la compilation : ils ne peuvent pas dépendre d'une inconnue (`E_NOT_CONSTANT`). Seule la branche choisie d'un `if` est vérifiée.
- `{nom = valeur, …}` est un enregistrement ; `r.nom` lit un champ.
- `import a.b` charge `stdlib/a/b.ptah`, sous le nom `b` (ou `as nom`). Une bibliothèque ne contient que des `fn`, des `type` et des `import`. Voir [ADR-022](../adr/ADR-022-functions-and-libraries.md).

## Engrenages : les bibliothèques `mech.gears` et `mech.profiles`

```text
import mech.gears
part roue { geometry = gears.spur_gear(1mm, 24, 6mm, backlash = 0.15mm) }
part tige { geometry = gears.ring_rack(1mm, 7.5mm, 20mm, 0.15mm) }       // crémaillère circulaire
part couronne { geometry = gears.bevel_gear(1mm, 54, 13, 6mm, 1.5mm, 0.1mm) }
```

- Développante 20°, saillie 1 module, creux 1,25 module ; `backlash` amincit chaque dent de la moitié du jeu. Tout est écrit en `.ptah` : les points d'un flanc, puis `polygon`, `extrude` ou `revolve`.
- `spur_gear` : plan XY, centrée, dent 0 sur +X. `ring_rack` : profil de crémaillère tourné autour de Z, centré, un creux sur z = 0. `bevel_gear(m, dents, dents_du_partenaire, largeur, dos)` : angle d'arbres 90°, cercle primitif dans z = 0, sommet du cône sur +Z, dent 0 sur +X ; chaque dent est la dent de l'engrenage virtuel (approximation de Tredgold) extrudée vers le sommet avec `extrude(..., scale)`.
- `mech.profiles` : `disc_hull` (enveloppe de deux disques), `regular_prism`, `xz_plate`.

## Boîtes à découpe laser : la bibliothèque `laser.box`

```text
import laser.box
param plywood: Length = 3mm
let coffret = box.tray((210mm, 210mm, 210mm), t = plywood, inside = true,
                       lid_height = 30mm, window_margin = 30mm, handle_hole = 4mm)
part coffret_monte { geometry = coffret.assembled }
laser_cut decoupe { parts = coffret.plates  thickness = plywood }
```

- Une fonction par couvercle : `tray` (couvercle-boîte à charnières vissées), `living` (le dos se plie par-dessus grâce à une charnière souple), `metal` (couvercle plat sur charnières métalliques), `closed` (cube fermé), `open` (boîte ouverte). La taille est extérieure, ou intérieure avec `inside = true`.
- Options (avec leur défaut) : `t` 3 mm, `finger` 10 mm, `lid_height` 30 mm, `hinges` 2 (0 à 4), `hinge_hole` 2,2 mm, `hinge_spacing` 10 mm, `hinge_offset` 4 mm, `notch` false et `notch_width` 30 mm, `handle_hole` (0 mm : pas de trou), `handle_holes` 1 ou 2, `handle_spacing` 32 mm, `window_margin` (0 mm : pas de fenêtre), `window_radius` 8 mm, `plexi_overlap` 10 mm, `bend_radius` 12 mm, `slit_pitch` 1,6 mm, `slit_length` 20 mm, `slit_bridge` 3 mm, `slit_width` 0,3 mm.
- Résultat : `panels` (chaque panneau à plat : `w`, `h`, `outline`, `holes`, `window`, `slits`), `plates` (chaque panneau en plaque, un `Solid`), `assembled` (la boîte fermée, d'un seul solide), `size`, `plexi`. Pour `tray` et `metal` aussi : `body` (la caisse), `lid` (le couvercle, fermé) et `hinge` (un point de l'axe des charnières, le long de x), pour monter le couvercle sur une liaison pivot ; voir `examples/coffret.ptah`.
- Les créneaux verticaux des faces avant et arrière commencent « sortis » : ces faces portent les cubes des huit coins. Le générateur du navigateur les commençait « rentrés », ce qui laissait à chaque coin un carré tenu par un seul sommet, perdu à la découpe.
- `laser.joints` donne les briques : `finger_runs`, `outline`, `fillet`, `rounded_rect`, `flex_slits`, `finger_cuts` (créneaux en solides, à soustraire d'une plaque).
- `ptahcad import-box parametres.json [--name N] [--out f.ptah]` écrit le programme d'une boîte enregistrée par le générateur web.

## Pièces plates à découper (`laser_cut`)

```text
laser_cut support {
    parts = [dossier, pied, pied]   // des `part` ordinaires ; listée deux fois = découpée deux fois
                                    // ou un enregistrement de solides : parts = boite.plates
    thickness = t                   // chaque pièce doit avoir un côté égal à t (à 0,02 mm près)
    kerf = 0.1mm                    // défaut 0,1 mm : contour grossi, trous réduits de kerf/2
    sheet = (300mm, 200mm)          // défaut (420 mm, 297 mm)
    gap = 5mm                       // défaut 3 mm
    tight = true                    // défaut false : ranger les pièces dans les creux des autres
    engrave = {dossier = motif}     // un solide par pièce à graver, posé comme un outil de découpe
}
```

- Chaque pièce est réalisée en CAO, coupée à mi-épaisseur ; la coupe donne le contour et les trous. Une pièce en plusieurs morceaux, ou sans côté égal à l'épaisseur, est refusée (`E_LASER_BAD_VALUE`).
- `engrave` grave la section du solide par le même plan, à mi-épaisseur de la pièce : le solide doit donc la traverser. Surface remplie en bleu, sans compensation du trait, coupée au bord de la pièce, sur la face vue de dessus (+z), de l'avant (-y) ou de la droite (+x) selon l'orientation de la plaque. Pas de texte pour l'instant.
- Sans `tight`, les pièces sont rangées par leur rectangle, vite et droit. Avec `tight = true`, elles le sont par leur vraie forme, dans les quatre sens et jusque dans les fenêtres des autres, à `gap` au moins : quelques secondes de plus, moins de plaque. Exemple : `examples/scanner_3d.ptah`, 2 planches au lieu de 3.
- `ptahcad build` écrit `<nom>.svg` (ou `<nom>-sheet<i>.svg`) et `<nom>.json`, en plus des STL et STEP de chaque pièce. Voir [ADR-021](../adr/ADR-021-laser-cut.md).

## Cartes électroniques : la bibliothèque `pcb` et le bloc `board`

```text
import pcb.layout as pcb
import pcb.parts as pp

let ldo = pcb.chip("Package_TO_SOT_SMD:SOT-23-5",
    [("VIN", "1"), ("GND", "2"), ("EN", "3"), ("NC", "4"), ("VOUT", "5")],
    pp.package(1.6mm, 2.9mm, 1mm), value = "AP2112K-3.3")   // lcsc = "C…" : numéro JLCPCB
let u1 = pcb.put(ldo, "U1", (0mm, 0mm), rotation = 90deg)
let c1 = pcb.put(pp.capacitor_0402(), "C1", (3mm, 0mm), value = "1u")
let p1 = pcb.put(pp.pad(), "P1", (-3mm, 0mm), side = "bottom")
let contour = pcb.rectangle(10mm, 8mm)
let pieces = [u1, c1, p1]

component carte { geometry = pcb.solid(contour, 0.8mm, pieces) }

board carte_pcb {
    outline = contour                    // polygone ; une encoche se dessine dans le contour
    thickness = 0.8mm                    // défaut 1,6 mm
    layers = 2                           // 1, 2, 4 ou 6 ; défaut 2
    holes = [(4mm, 3mm, 0.5mm)]          // trous ronds (x, y, rayon)
    heads = 1.2mm                        // rayon que prend une tête de vis autour de chaque trou
    cutouts = []                         // découpes intérieures (polygones)
    parts = pieces
    nets = [pcb.net("GND", [pcb.pin(u1, "GND"), pcb.pin(c1, "p2")]),
            pcb.net("VIN", [pcb.pin(u1, "VIN"), pcb.pin(u1, "EN"), pcb.pin(c1, "p1"),
                            pcb.pin(p1, "p")])]
}
```

- `"..."` est un `Text` (sur une ligne) ; on le compare avec `==` et `!=`, `+` met deux textes bout à bout.
- Une puce est un enregistrement : empreinte KiCad `bibliothèque:empreinte`, broches `("NOM", "pastilles")` (`"5,33"` pour plusieurs pastilles), corps posé sur z = 0. `put` la place sous un désignateur, en `(x, y)`, tournée de `rotation` vue de dessus, côté `"top"` ou `"bottom"`. Une broche nommée `NC…` peut rester libre.
- Le bloc `board` vérifie désignateurs, broches et nets (`E_PCB_*`), puis à la construction le contour, les recouvrements (`W_PCB_OVERLAP`), les numéros LCSC (`W_PCB_NO_LCSC`) et les broches libres (`W_PCB_UNCONNECTED`).
- `ptahcad build` écrit `<board>.net` (netlist KiCad), `<board>.kicad_pcb`, `<board>-bom.csv` et `<board>-cpl.csv` (JLCPCB), `<board>-pcb.json`, et, si KiCad est installé, `<board>-kicad.kicad_pcb` avec ses empreintes et le rapport DRC. Exemple : `examples/demo_board.ptah`. Voir [ADR-024](../adr/ADR-024-pcb-in-the-dsl.md).

### Placement automatique

- `pcb.put(..., fixed = true)` garde un composant en place ; les pastilles (`pp.pad()`, empreintes `TestPoint:`) sont fixes d'office.
- Le placeur (onglet Optimisation > Électronique, ou `ptahcad.api.placements`) déplace et tourne d'un quart de tour les autres composants : dans le contour, hors des trous et découpes, sans recouvrement sur une même face (dégagement 0,25 mm par défaut), avec des liaisons courtes qui se croisent le moins possible (croisements comptés entre pastilles). Il réécrit les positions dans les appels `pcb.put` écrits en toutes lettres ; une position calculée reste telle quelle (`W_PCB_PLACEMENT_NOT_WRITTEN`). Voir [ADR-026](../adr/ADR-026-component-placement.md).
- `ptahcad place fichier.ptah` fait la même chose en ligne de commande et dit combien de liaisons se croisent avant et après ; `--write` réécrit le fichier, `--seed 3` part d'un autre tirage, `--effort 3` cherche trois fois plus longtemps, `--heat 0.3` garde l'essentiel du placement de départ.
- `choices` laisse le placeur choisir les broches d'un microcontrôleur, là où plusieurs conviennent : `choices = [(["MOTEUR_G", "MOTEUR_D"], "TIM[1-4]_CH[1-4]")]` dit que ces nets peuvent prendre n'importe quelle broche dont une fonction (`d.can`) répond à ce motif. Une fonction ne sert qu'une fois. La broche et sa fonction sont réécrites là où le programme les écrit en toutes lettres, sur une même ligne avec le nom du net : `("MOTEUR_G", "PA2", "TIM2_CH3")`.
- Un composant en plusieurs morceaux (`d.piece("PICO")` dans leurs `facts`) porte un nom commun : un module enfiché sur deux supports, ou plusieurs puces en chaîne qui font le même travail. `uses`, les nets et `circuit` emploient ce nom comme un repère : `("PICO", "GP5")` va au support qui a cette broche, et une broche présente sur tous les morceaux (la masse) les relie tous. `choices` cherche alors les broches libres sur tous les morceaux, et une fonction ne sert qu'une fois pour l'ensemble. Exemple : `examples/demo_board.ptah`.

### Simulation du circuit : `pcb.circuit`

```text
import pcb.circuit as e

let ldo = pcb.chip("Package_TO_SOT_SMD:SOT-23-5", [...], pp.package(1.6mm, 2.9mm, 1mm),
    model = [e.regulator("VIN", "VOUT", "GND", 3.3V)])        // nœuds = noms de broches
let r1 = pcb.put(pp.resistor_0402("10k", r = 10kohm), "R1", (2mm, 0mm))

board carte_pcb {
    ...
    circuit = [e.battery("VBAT", "GND", 3.7V, capacity = 35mAh),
               e.motor("MOT_A", "MOT_B", 15ohm, l = 50uH),
               e.pulse("MOT_IN1", "GND", 0V, 3.3V, 20kHz, duty = 0.5)]   // éléments propres à la carte
    simulate = e.transient(stop = 2ms, step = 1us)
}
```

- Éléments : `resistor`, `capacitor`, `inductor`, `voltage`, `pulse`, `step`, `current`, `diode`, `regulator`, `converter` (découpage : rendement au lieu du même courant), `limiter` (fusible électronique : passe, puis tient son courant), `charger`, `switch`, `load`, `bridge`, `battery`, `motor`, `controlled`. `regulator` et `converter` perdent un peu de tension en charge : `out` est leur résistance de sortie (50 mΩ par défaut). Dans un `converter`, `on` est la résistance moyenne des interrupteurs, dont la perte croît avec le carré du courant, et `efficiency` le reste. Un nœud est une broche du composant (son net), un net de la carte dans `circuit`, ou `"~x"` pour un nœud interne. La masse est le net `GND` (ou `0`, `VSS`).
- `ptahcad` résout le point de repos et le transitoire (ADR-025), signale les nœuds reliés à un seul élément (`W_CIRCUIT_FLOATING`), les régulateurs en chute (`W_CIRCUIT_DROPOUT`), et recalcule le point de repos avec ngspice s'il est installé (`W_CIRCUIT_SPICE_MISMATCH` au-delà de 1 mV). L'autonomie d'une batterie est sa capacité divisée par le courant moyen du transitoire.
- `controlled(de, vers, haut, bas, g)` : un courant égal à `g` fois la tension entre deux nœuds, pour le modèle d'une mesure de courant. `load` ne tire son courant qu'au-dessus de 1 V : une carte éteinte ne consomme rien.

### Commander une carte : `pcb.fab`, `pcb.review`, `pcb.datasheet`

```text
import pcb.fab as fab
import pcb.review as review
import pcb.delivery as delivery
import pcb.datasheet as d

let ldo = pcb.chip("Package_TO_SOT_SMD:SOT-23-5", [...], pp.package(1.6mm, 2.9mm, 1mm),
    lcsc = "C51118", model = [e.regulator("VIN", "VOUT", "GND", 3.3V)],
    facts = concat(d.supply("VIN", "GND", 2.5V, 6V, 1uF),        // plage, condensateur demandé
                   [d.bypass("VOUT", "GND", 1uF, 5mm), d.level("EN"),
                    d.amps("VOUT", 600mA), d.heat(180K/W, 125degC)]))

board carte_pcb {
    ...
    fab = fab.jlcpcb(4)                  // pistes, trous et épaisseurs que le fabricant sait faire
    review = review.careful()            // part des limites permise, air à 40 °C, chute de 1 %
    delivery = delivery.france()         // port, droits de douane et TVA, pour le prix
    worst = [e.battery("VBAT", "GND", 4.2V), e.resistor("J2.V", "J2.GND", 2ohm)]   // le cas le plus dur
    lasting = [e.battery("VBAT", "GND", 3.7V), e.resistor("J2.V", "J2.GND", 5ohm)]   // des heures durant
    uses = [("U1", "PA9", "USART1_TX")]  // fonction prise par une broche
    near = [(pcb.pin(l1, "p2"), pcb.pin(c4, "p1"), 5mm)]   // deux broches à garder proches
    apart = ["Une batterie LiPo 1S de 35 mAh."]   // à acheter ailleurs, en toutes lettres
}
```

- `worst` donne la largeur du cuivre et le courant des contacts ; `lasting` donne la chaleur, qui met des minutes à monter. Sans `lasting`, la chaleur est celle de `worst`.
- `apart` liste ce que l'usine ne pose pas ; la page de commande le répète.
- `near` rapproche deux broches que rien d'autre ne rapproche : la bobine d'un convertisseur et son condensateur de sortie, un capteur de courant et sa résistance. Le placeur en tient compte, la vérification le contrôle (`near_far`). Une fiche technique le demande avec `d.near("FB", 6mm)`, pour tout ce qui est relié à la broche.
- `heads` : sous une tête de vis, ni composant, ni piste, ni plan alimenté ; la masse seule y passe.
- `facts` recopie la fiche technique : `volts` (écart permis entre deux broches), `amps`, `watts`, `heat` (résistance thermique et jonction maximale), `bypass` (condensateur au moins aussi gros, pas plus loin que), `level` (broche à ne pas laisser en l'air), `pull` (résistance vers un niveau), `can` (fonction possible d'une broche), `swing` (niveaux entre lesquels un programme fait bouger ses broches), `listens` (broche que le programme de démarrage d'une puce écoute : rien d'extérieur ne doit la faire bouger), `piece` (morceau d'un composant plus grand), `raised` (module posé sur des supports : sa chaleur part dans l'air, pas dans la carte), `near` (ce qui est relié à la broche ne doit pas être plus loin que), `supply` (`volts` et `bypass` ensemble), `mark` (le signe imprimé devant la broche : +, -). `rating` est le courant que tient un contact ou une bobine.
- `fab` est un enregistrement de `pcb.fab` ; tout champ se change, et un autre fabricant s'écrit de la même façon. `review` règle la sévérité.
- `fab.jlcpcb(2)` : deux couches de cuivre. Le dessous reste un plan de masse, où les pistes ne passent que si le dessus est pris.
- `spacing` dans `fab` : l'écart que les machines de l'usine demandent entre deux pièces, une ligne par couple de boîtiers (`("SOIC & _0402_", 0.4mm)`, la première qui convient compte). `ptahcad place` le garde, `ptahcad order` signale les pièces plus proches.
- `mark("VCC", "+")` dans `facts` : ce qui est imprimé devant une broche, un signe ou un mot (`mark("NC_VBUS", "USB")` : le bout d'un module qui va de ce côté). Une prise qui entre dans les deux sens et dont rien d'imprimé ne dit le sens est signalée.
- Prix : `fab` porte aussi les tarifs de l'usine (`prices`), ses finitions avec l'écart entre broches qu'elles permettent (`finishes`) et les trous comptés en supplément. `delivery` (`pcb.delivery` : `france()`, `europe("Allemagne", 0.19)`) ajoute le port, les droits et la TVA. `ptahcad order` donne alors le prix pour le plus petit assemblage et pour un lot ; sans `delivery`, il s'arrête à la porte de l'usine.
- `ptahcad order fichier.ptah --lang fr` trace les pistes, remplit les plans, contrôle le cuivre et chaque limite, lit le stock (`--offline` : garde le dernier relevé) et écrit un dossier par carte : `COMMANDER.md`, Gerber et perçage en zip, nomenclature, positions, images (chaque couche de cuivre, et la carte telle qu'elle arrive, avec le nom de chaque prise), la carte en 3D dans une page à ouvrir (`NOM-3d.html`) et en solide (`images/NOM.glb`), projet KiCad, `report.json`. Le verdict est « commandable » s'il ne reste aucun problème. `ptahcad doctor` dit quels outils manquent et comment les installer. Voir [ADR-033](../adr/ADR-033-electronics-chain.md).
- Températures : `degC` et `K` sont la même unité, comptée depuis 0 °C ; `40degC + 15K` vaut 55 °C.

### Programme du microcontrôleur : `pcb.program`

```text
import pcb.program as run

board carte_pcb {
    ...
    program = run.program(run.stm32f072("U1"), [       // run.pico("PICO") pour un Raspberry Pi Pico
        run.servo("HANCHE", "gauche", run.on("HANCHE"), lowest = -40deg, highest = 60deg),
        run.measure("ALIM", "V", run.on("ALIM"), 6.1),       // 6,1 V par volt sur la broche
        run.limits("ALIM_FAUSSE", "all", "ALIM", 4.5, 5.7, after = 20ms),
        run.enable(["gauche"], "SERVOS_ON"), run.light("status", "TEMOIN")])
}
```

- PtahCAD porte un programme pour chaque puce, le même pour toutes les cartes. `program` lui dit ce qui est branché : une ligne par élément, dans l'ordre où elles se nomment (une chaîne avant ses servos, une mesure avant ses limites).
- Les lignes nomment des nets, jamais des broches : le compilateur trouve la broche, sa fonction (`uses`) et le numéro qui la sélectionne (troisième champ de `d.can`). Changer de broche avec `ptahcad place` change donc aussi le programme.
- `servo` (impulsions, réglées par `hobby`), `bus` et `bus_servo` (servos qui répondent), `chain` (registres à décalage), `enable` (courant d'un groupe), `measure`, `mux` (plusieurs tensions sur une broche), `input` (capteur oui ou non), `motion` (centrale inertielle), `limits` et `fault` (ce qui coupe, et qui), `times` (silences), `switch`, `light`. `run.behind(...)` place un servo ou une tension derrière une pièce partagée.
- `ptahcad firmware fichier.ptah` écrit le fichier à mettre dans la puce (`.uf2` à glisser sur le lecteur que montre un Pico, `.bin` pour le chargeur d'un STM32) et l'essaie d'abord sur une puce simulée ; `--untried` passe l'essai. `ptahcad order` fait de même et joint le fichier à la commande.
- À côté du programme, `ptahcad_board.py` parle à la carte depuis un Raspberry Pi, un Jetson ou un ordinateur : `with Board.find() as board: board.move({"SERVO_1": 30}, seconds=1)`, puis `board.state.measures["SUPPLY"]`. Les noms sont ceux des lignes. `ptahcad talk` montre les mesures et bouge un servo sans rien écrire ; `ptahcad talk --loader` met la carte en attente d'un nouveau programme, sans toucher à son bouton.
- `ptahcad virtual fichier.ptah` fait tourner la carte dans l'ordinateur, au bout d'un port série : son vrai programme sur la puce simulée, en temps réel. En Python, `ptahcad.api.virtual_board` donne la même carte, avec `look()` (ce que font ses broches), `touch("SUPPLY", 9)` et `feel(...)` (ce qu'elle mesure).
- Sont des erreurs : une ligne que le programme ne comprend pas (`program_line`), un net qui n'arrive pas à la puce (`program_far`), une broche commandée par deux lignes (`program_twice`), un texte trop long (`program_large`), un essai manqué (`trial_failed`). Un net qui arrive à la puce pour rien est signalé (`program_idle`). Voir [ADR-035](../adr/ADR-035-board-program.md).

## Objets scannés ([ADR-030](../adr/ADR-030-scanned-objects.md))

```text
let jetson_envelope = mesh("scans/jetson.stl")       // maillage fermé, en mm
component jetson {
    material = lumped(238g)
    geometry = jetson_envelope
    keep_clear = translate(box(90mm, 24mm, 16mm), (0mm, 52mm, 9.6mm))   // devant les prises
    interface under = mount(axis = (0, 0, -1), xaxis = X)
}
```

- `mesh(file)` : un `Solid` lu dans un fichier STL (binaire ou ASCII), OBJ ou PLY (ASCII ou binaire petit-boutiste), en millimètres. Cherché dans `PTAHCAD_MESH_PATH` (dossiers séparés par `:`), puis `compiler/library`, puis le dossier courant ; `..` est refusé. Le maillage doit être fermé et orienté vers l'extérieur : `E_MESH_NOT_CLOSED`, `E_MESH_INVALID`, `E_MESH_NOT_FOUND`, `E_MESH_FORMAT`. L'onglet Scan du studio produit de tels fichiers à partir d'un scan brut.
- `keep_clear = Solide` (au plus une fois par `part` ou `component`, `E_DUPLICATE_KEEP_CLEAR`) : l'espace, dans le repère de la pièce, qu'aucune autre instance d'un assemblage ne doit occuper (prises, sortie d'air, câbles). `ptahcad build` le vérifie au repos et à chaque limite de chaque liaison : `W_ASM_KEEP_CLEAR`, avec le volume qui entre.

## Catalogue et robots : les bibliothèques `catalog` et `robots`

- `catalog.servos`, `catalog.computers`, `catalog.batteries`, `catalog.sensors`, `catalog.mechanics`, `catalog.modules` : une fonction par objet, qui rend un enregistrement (forme, masse, vis, puis couple, vitesse, tension et courant, ou capacité et décharge). Le champ `estimated` nomme ce qui n'a pas de source et doit être mesuré sur la pièce. `batteries.pack(b, series, parallel)` assemble des batteries identiques et `batteries.packs(b, most)` donne tous les assemblages possibles : le dimensionnement compte alors les batteries. `servos.all()` et `batteries.all()` donnent les listes, du plus léger au plus lourd.
- `catalog.modules` : modules électroniques tout faits (carte moteurs SKR Pico, convertisseur 5 V, anneau de LED, microrupteur). Les caméras `rpi_camera_3` et `rpi_camera_3_wide` de `catalog.sensors` portent leur optique : focale, ouverture, taille d'un pixel, champs, mise au point la plus proche.
- `robots.biped` : la géométrie d'un bipède de 15 servos à partir d'un servo, d'un ordinateur, d'une batterie et d'une caméra.
- `robots.sizing` : `needs(autonomy, walk, ...)` dit ce qu'on demande ; `size(servo, computer, battery, camera, need)` calcule masse, efforts, courants et marges (`checks.torque`, `.speed`, `.autonomy`, `.current`, `.plug`, `.cells`, `.servo_voltage`, `.computer_voltage`, à garder au-dessus de 1) ; `best(candidates(...))` rend le robot le plus léger qui passe.
- `robots.power` : la carte des moteurs (`design`) : protection des batteries, un fusible électronique et un bus par membre, microcontrôleur, centrale inertielle, arrêt d'urgence ; `trial` décrit la marche, le court-circuit d'une jambe et l'arrêt d'urgence pour `simulate`. `robots.shapes` : chaque pièce imprimée comme un problème pour `generate`, avec les efforts mesurés pendant la marche.
- Exemple : `examples/mini_bipede.ptah`. Changer d'ordinateur est une ligne ; servos, batterie, géométrie, carte et efforts suivent.

## Design génératif

```text
generate support {
    domain = espace                      // Solid : volume de conception
    keep = [collier, pattes]             // toujours plein (Solid ou liste)
    avoid = [tube, trous]                // toujours vide (Solid ou liste)
    attached = boitier_du_servo          // vissé à la pièce : la raidit, sans en faire partie
    fixed = pattes                       // appuis
    loads = [(collier, (0N, 0N, -150N))] // (région, force) ou liste
    volume = 0.25                        // fraction du domaine gardée
}
```

- Champs requis : `domain`, `fixed`, `loads` (ou `cases`), `volume`. Facultatifs : `keep`, `avoid`, `attached`, `voxel` (défaut : environ 15 000 voxels dans la boîte du domaine), `min_member` (épaisseur minimale garantie de chaque brin ou voile, défaut 5 × `nozzle`, jamais moins de deux voxels ; c'est aussi le rayon du filtre ; ADR-029), `nozzle` (diamètre de buse, 0,4 mm), `modulus` (3,5 GPa), `poisson` (0,35), `material` (pour la masse), `iterations` (80).
- `attached` décrit les corps vissés à la pièce (un boîtier de servo). Ils portent les efforts avec elle, comme pleins et du même matériau, et ne comptent ni dans le volume, ni dans la contrainte, ni dans le STL. Laisser un voxel de jeu là où ils ne font que la frôler, sinon le calcul les y colle.
- Une région plus fine qu'un voxel agit sur les voxels qui la touchent. Une force est répartie également sur les nœuds de sa région.
- Résultat : forme la plus rigide trouvée pour ce volume (BESO sur voxels), sans membre plus fin que deux voxels (le volume final dépasse donc un peu `volume`), lissée, limitée au `domain`, avec les formes exactes de `keep` ajoutées et celles d'`avoid` retirées ; STL. Une pièce en plusieurs morceaux est signalée. Pas un certificat de résistance. Voir [ADR-020](../adr/ADR-020-generative-design.md).
- Plusieurs cas de charge : `cases = [cas1, cas2, ...]` à la place de `loads`, chaque cas étant une charge ou une liste de charges qui agissent ensemble ; les cas agissent un par un et la forme minimise la somme des souplesses. `symmetry = Y` (ou `[X, Z]`) impose des plans de symétrie passant par le milieu du domaine. `api.generate(..., verify=True)` recalcule la forme finale avec CalculiX (C3D8I) quand `ccx` est installé. Voir [ADR-023](../adr/ADR-023-topology-solver.md).

## Non implémenté (planifié)

Parties paramétrées instanciées avec des valeurs différentes, contours multiples dans un `Profile`, opérations booléennes 2D, `fillet` et `chamfer` 3D, `and/or` dans les contraintes sur des inconnues, bibliothèques de l'utilisateur hors de la bibliothèque standard. Voir [ROADMAP.md](../development/ROADMAP.md).
