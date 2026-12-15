from build123d import *
with BuildPart() as p:
    with BuildSketch(Plane.XZ):
        Polygon((8, 70), (10, 70), (10, 45), (16, 25), (16, 0), (14, 0), (14, 25), (8, 45), align=None)
    revolve(axis=Axis.Z)
piece = p.part
