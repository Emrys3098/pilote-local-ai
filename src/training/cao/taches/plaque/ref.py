from build123d import *
with BuildPart() as p:
    Box(100, 60, 3, align=(Align.CENTER, Align.CENTER, Align.MIN))
    fillet(p.edges().filter_by(Axis.Z), radius=6)
    with Locations(Plane.XY.offset(3)):
        with GridLocations(84, 44, 2, 2):
            CounterSinkHole(radius=2.25, counter_sink_radius=4.25, counter_sink_angle=90)
    with BuildSketch():
        SlotCenterToCenter(30, 10)
    extrude(amount=3, mode=Mode.SUBTRACT)
piece = p.part
