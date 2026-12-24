"""From a board of the program to files a board house accepts (ADR-033).

The stages, each one checked before the next: rules of the house, currents of each pin,
tracks and vias, copper areas for the strong currents, design rules, electrical review,
heat, parts in stock, and a verdict. Outside programs (KiCad, Freerouting) run as separate
processes on files; :mod:`ptahcad.electronics.tools` finds them.
"""
