from build123d import *
with BuildPart() as p:
    Cylinder(6, 20, align=(Align.CENTER, Align.CENTER, Align.MIN))
    Cylinder(1.7, 20, align=(Align.CENTER, Align.CENTER, Align.MIN), mode=Mode.SUBTRACT)
    with BuildSketch():
        RegularPolygon(5.6 / 2 / 0.8660254037844386, 6, rotation=30)
    extrude(amount=2.6, mode=Mode.SUBTRACT)
piece = p.part
