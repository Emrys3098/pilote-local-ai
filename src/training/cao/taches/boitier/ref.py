from build123d import *
with BuildPart() as b:
    Box(80, 50, 30, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(b.edges().filter_by(Axis.Z), radius=3)
    with Locations((0, 0, 2)):
        Box(76, 46, 30, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
with BuildPart() as c:
    Box(80, 50, 2, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(c.edges().filter_by(Axis.Z), radius=3)
    with Locations((0, 0, 2)):
        Box(75.4, 45.4, 4, align=(Align.CENTER, Align.CENTER, Align.MIN))
        Box(72.4, 42.4, 4, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
pieces = {"boite": b.part, "couvercle": c.part}
