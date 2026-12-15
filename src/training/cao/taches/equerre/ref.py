from build123d import *
with BuildPart() as p:
    with Locations((0, 0, 0)):
        Box(60, 30, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
    with Locations((0, -13, 0)):
        Box(60, 4, 44, align=(Align.CENTER, Align.CENTER, Align.MIN))
    arete = p.edges().filter_by(Axis.X).filter_by_position(Axis.Z, 3.99, 4.01).filter_by_position(Axis.Y, -11.01, -10.99)
    fillet(arete, radius=3)
    with Locations((20, 3, 0), (-20, 3, 0)):
        Cylinder(2.25, 10, mode=Mode.SUBTRACT)
    with Locations(Location((20, 0, 30), (90, 0, 0)), Location((-20, 0, 30), (90, 0, 0))):
        Cylinder(2.25, 40, mode=Mode.SUBTRACT)
piece = p.part
