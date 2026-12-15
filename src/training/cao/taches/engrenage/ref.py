from build123d import *
import math
m, z, alpha = 1.5, 18, math.radians(20)
rp, rb, ra, rf = m * z / 2, m * z / 2 * math.cos(alpha), m * z / 2 + m, m * z / 2 - 1.25 * m
def inv(a): return math.tan(a) - a
demi = math.pi / (2 * z) + inv(alpha)          # demi-angle de la dent au cercle de base
def point(r, cote):
    a = math.acos(min(1, rb / r)) if r >= rb else 0.0
    th = demi - inv(a)
    return (r * math.cos(th), cote * r * math.sin(th))
rs = [rb + (ra - rb) * i / 30 for i in range(31)]
flanc = [point(r, 1) for r in rs]
dent = [(rf * math.cos(demi), rf * math.sin(demi))] + flanc + [point(r, -1) for r in reversed(rs)] + [(rf * math.cos(demi), -rf * math.sin(demi))]
with BuildPart() as p:
    Cylinder(rf + 0.01, 8, align=(Align.CENTER, Align.CENTER, Align.MIN))
    for k in range(z):
        with BuildSketch(Plane.XY.rotated((0, 0, 360 * k / z))):
            Polygon(*dent, align=None)
        extrude(amount=8)
    with BuildSketch():
        Circle(4)
        with Locations((3.5 + 2, 0)):
            Rectangle(4, 10, mode=Mode.SUBTRACT)
    extrude(amount=8, mode=Mode.SUBTRACT)
piece = p.part
