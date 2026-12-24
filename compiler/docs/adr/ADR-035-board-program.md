# ADR-035 — Le programme des cartes : un seul par puce, la carte dans un texte

- Statut : Proposé
- Date : 2026-12-23
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
ADR-033 mène une carte du DSL à la commande. Une carte livrée sans programme ne fait rien, et celui qui la commande ne programme pas forcément de microcontrôleurs. Le programme doit donc sortir de la même chaîne que la carte, et être essayé avant d'avoir payé quoi que ce soit.

## Problème
Faire marcher chaque nouvelle carte sans écrire de programme pour elle, et prouver avant la commande que ce programme, sur ces broches-là, bouge les servos et coupe le courant quand il le faut.

## Alternatives
1. **Un programme par carte**, écrit par le compilateur (C ou Rust), compilé à chaque changement.
2. **Un programme par puce**, identique pour toutes les cartes, qui lit au démarrage un texte décrivant la carte.
3. Un programme existant (Klipper, Arduino, ESPHome) avec un fichier de réglages.
4. **Essai** : (a) sur une carte de développement ; (b) sur un simulateur existant ; (c) sur une puce simulée écrite ici, qui exécute les octets mêmes du programme.

## Critères de décision
Aucun outil de compilation chez l'utilisateur ; rien de propre à une carte dans le programme ; un arrêt sûr même si l'ordinateur se tait ou si le programme se bloque ; l'essai porte sur les octets qui seront dans la puce ; gratuit et hors ligne.

## Décision
2 et 4c, dans `firmware/` (Rust, sans allocation, sans système d'exploitation).

- `core` décide et ne connaît aucun matériel ; `board` parle à la puce ; `sim` la simule.
- Le champ `program` d'une carte (`pcb.program`) donne ces éléments par leurs nets. Le compilateur en tire les broches, écrit le texte, le lit comme le fera la puce, et refuse une broche commandée deux fois ou un net qui n'arrive nulle part.
- Le compilateur porte les programmes et les puces simulées en un seul fichier WebAssembly (`programs.wasm`, 0,6 Mo, `make build` dans `firmware/`), exécuté comme le placeur (ADR-036). `ptahcad firmware` et `ptahcad order` écrivent le fichier de la puce et font l'essai (10 à 13 s) sans rien compiler.
- Le texte, une ligne par élément, porte le nom du net, la broche, sa fonction et le numéro qui la sélectionne. Les genres sont généraux : `pulses`, `servo`, `bus`, `chain`, `mux`, `i2c`, `measure`, `input`, `fault`, `guard`, `enable`, `switch`, `light`, `imu`, `times`, `end`. Une ligne fausse, ou un texte coupé, laisse une carte qui ne bouge rien et qui dit pourquoi.
- La carte rend son texte à l'ordinateur qui le demande : le logiciel du robot connaît les articulations sans fichier à recopier.
- Une boucle, une étape par milliseconde : lire, décider, écrire. Un chien de garde de 0,2 s ; une erreur du programme redémarre la puce ; les broches qui donnent le courant sont basses dès le premier instant.
- Deux puces : le STM32F072 soudé sur une carte, et le RP2040 d'un Raspberry Pi Pico enfiché (`examples/demo_board.ptah`). Le programme et les essais sont les mêmes ; seuls changent un dossier de `board` et un de `sim`.
- Vingt-quatre servos sur trois fils : une petite machine du RP2040 (PIO) répète une liste de changements à des registres à décalage, sans le processeur. Un programme occupé ou bloqué ne déforme donc aucune impulsion.
- Écrans, capteurs de distance et autres modules à deux fils (I2C) : la carte porte ce que l'ordinateur dit et rapporte la réponse, sans connaître aucun module. Un nouveau capteur ne change donc ni la carte ni son programme. Un échange à la fois, de 255 octets au plus dans chaque sens ; plusieurs se suivent sans que le module voie de coupure. La boucle n'attend jamais un module : sans un octet pendant 0,2 s, elle reprend les fils et le dit. RP2040 seulement.
- Trames COBS et CRC-16, par USB. Pas de réponse aux consignes : l'état de la carte part toutes les 10 ms.
- Côté ordinateur, un seul fichier Python (`ptahcad_board.py`, pyserial pour seule dépendance), le même pour toutes les cartes et joint à chacune : il lit ce que la carte dit d'elle-même, puis donne servos, mesures et capteurs par leur nom. Il redit les consignes à la place du programme du robot, et ne redémarre jamais seul après une panne. `board.plug()` a les méthodes de `smbus2.SMBus` et de `busio.I2C` : les programmes publiés pour un module sur un Raspberry Pi marchent à travers la carte, sans rien y changer.
- La même puce simulée sert de carte virtuelle : en temps réel, au bout d'un port série, avec des tensions, des capteurs et une inclinaison que l'on change. Le logiciel d'un robot s'écrit et s'essaie donc avant d'avoir la carte.
- La puce simulée est écrite d'après le manuel de référence et ne partage aucun code avec le programme : elle exécute les instructions ARMv6-M une à une et ne montre que des broches et des paquets USB. Les essais (`trial.rs`) prennent le texte de n'importe quelle carte.

## Arguments favorables
Carte du petit bipède (STM32F072, 11 servos), essayée sur la puce simulée :
- 11 impulsions justes à 2 µs près toutes les 20 ms, aucune ailleurs, limites d'angle tenues ;
- courant coupé en 4 ms sur une surcharge, en 25 ms sur une tension fausse, en 200 ms si le programme se bloque ;
- ordinateur muet : tout reste en place, puis les servos sont libérés après 10,2 s ;
- 51 Ko de programme sur 58, au moins 3,3 Ko de mémoire vive jamais touchés.
- L'essai a trouvé de vrais défauts avant toute carte : une pile qui débordait au démarrage, une coupure deux fois trop lente, et une horloge qui prenait 20 % de retard quand tout bougeait à la fois.

Une carte à Pico (24 servos, 8 capteurs), essayée de même sur un RP2040 simulé, le processeur dormant les neuf dixièmes du temps :
- 24 impulsions justes, toutes les 20 ms, chacune sur sa sortie et aucune ailleurs ;
- huit tensions lues l'une après l'autre à 0,1 % près, courants des deux côtés, huit capteurs ;
- courant coupé 61 ms après une tension d'entrée fausse, 113 ms après une surcharge, 200 ms après un blocage du programme ;
- 65 Ko de programme sur 2 Mo, 234 Ko de mémoire vive jamais touchés.
- Prise I2C à 100 kHz : 255 octets lus en 26 ms, un rapport toutes les 10 ms pendant ce temps, fils bloqués signalés en 0,2 s. L'essai a trouvé deux défauts avant toute carte : un départ répété trop tôt pour la norme, et des fils qui restaient tenus par un module coupé au milieu d'un octet. Cinq programmes publiés (`adafruit_ssd1306`, `luma.oled`, `adafruit_bme280`, `bme280`, `adafruit_vl53l1x`) marchent sur la carte virtuelle.
- Treize fautes mises exprès dans le programme (sorties décalées d'un cran, horloge trop rapide pour les registres, mesure lue trop tôt, chien de garde trop lent…) : les essais les voient toutes.

## Arguments défavorables
- La puce simulée peut se tromper comme nous sur un point du manuel. La première carte réelle reste l'épreuve.
- Chaque nouvelle puce demande un module dans `board` et sa carte des registres dans `sim`.
- Le texte est limité à 4 Ko, soit une centaine d'éléments.

## Conséquences
- Le compilateur livre les programmes prêts à graver : l'utilisateur n'a pas besoin de Rust.
- Sur un Pico, le programme et le texte forment un seul fichier UF2 que l'on dépose sur le lecteur que montre la puce : aucun logiciel à installer.
- Le texte écrit d'après la carte a corrigé celui qui l'avait été à la main : le courant de la carte du petit bipède y était compté deux fois trop petit. Un essai manqué, ou une ligne fausse, rend la carte non commandable.
- `ptahcad talk` et `ptahcad virtual` donnent les deux bouts du câble ; `firmware/README.md` décrit les trames, pour un autre langage.
- Changer `firmware/` demande de refaire `programs.wasm` : un test du compilateur compare la somme des sources à celle qu'il porte.

## Conditions de réévaluation
- Un module à deux fils qu'il faut lire à un rythme que l'USB ne tient pas (environ 250 lectures par seconde sur la carte virtuelle).
- Une carte qui demande une boucle rapide (moteurs sans balais, plus de 1 kHz).
- Un écart entre la puce simulée et la première carte réelle.
