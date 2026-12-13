# car-body-lite: a body-class part as one shape program, without
# execute_python. Model mm, Y up; the body runs along X with its nose at -X, its symmetry plane is Front (Z = 0).

# Base: a half pebble skinned through five C curves (each from the floor seam around the +Z side up to the roof
# seam), mirrored into a closed tube, capped at both ends and knitted into one solid 120 x 40 x 50.
model.curve('C1', [(-60, 8, 0), (-60, 8.25, 5.09), (-60, 10.18, 11.37), (-60, 17, 15), (-60, 23.82, 11.37), (-60, 25.75, 5.09), (-60, 26, 0)])
model.curve('C2', [(-30, 2, 0), (-30, 2.47, 7.63), (-30, 6.12, 17.05), (-30, 19, 22.5), (-30, 31.88, 17.05), (-30, 35.53, 7.63), (-30, 36, 0)])
model.curve('C3', [(0, 0, 0), (0, 0.55, 8.48), (0, 4.84, 18.95), (0, 20, 25), (0, 35.16, 18.95), (0, 39.45, 8.48), (0, 40, 0)])
model.curve('C4', [(30, 1, 0), (30, 1.51, 8.14), (30, 5.48, 18.19), (30, 19.5, 24), (30, 33.52, 18.19), (30, 37.49, 8.14), (30, 38, 0)])
model.curve('C5', [(60, 6, 0), (60, 6.33, 5.77), (60, 8.91, 12.88), (60, 18, 17), (60, 27.09, 12.88), (60, 29.67, 5.77), (60, 30, 0)])
half = model.boundary_surface('Half', ['C1', 'C2', 'C3', 'C4', 'C5'])
other = model.mirror('Other', [half], plane='Front')
shell = model.knit('Shell', [half, other], solid=False)
nose = model.planar_surface('Nose', shell, at=(-60, 17, 0))
tail = model.planar_surface('Tail', shell, at=(60, 18, 0))
pebble = model.knit('Pebble', [shell, nose, tail])

# Lip: the side profile of the chin, cut through the whole width from a plane beside the body.
side = model.plane('Side', origin=(0, 0, 30), normal=(0, 0, 1))        # plane coordinates (u, v) = (x, y)
chin = model.outline('LipOutline', side, [
    ('spline', [(-34, 2), (-40, 4), (-46, 5.9), (-52, 7.8), (-57, 9.4), (-61, 10.6)]),
    ('line', (-61, 10.6), (-64, 10.6)), ('line', (-64, 10.6), (-64, -3)), ('line', (-64, -3), (-34, -3)),
    ('line', (-34, -3), (-34, 2))])
lip = model.extrude('Lip', chin, operation='cut', direction=(0, 0, -1), until='through_all', scope=[pebble])

# Front niche (a fog lamp): a flat floor 1.5 mm under the plane tangent to the front corner, walls at 25 degrees.
lamp = model.plane('LampPlane', origin=(-50, 14, 17.242), normal=(-0.2487, -0.3144, 0.9161))
niche = model.recess('Niche', lip, model.outline('NicheOutline', lamp, [
    ('line', (-4, -2.5), (4, -2.5)), ('arc', (4, -2.5), (6.5, 0), (4, 2.5)),
    ('line', (4, 2.5), (-4, 2.5)), ('arc', (-4, 2.5), (-6.5, 0), (-4, -2.5))]), depth=1.5, draft=25)

# Window: a plane through three points just outside the side; they are the corners of the pane.
A, B, C = (-21.06, 23.63, 25.3), (18.94, 23.63, 26.62), (10.94, 33.63, 22.96)
window = model.plane('WindowPlane', points=(A, B, C))
ab, ac = [q - p for p, q in zip(A, B)], [q - p for p, q in zip(A, C)]
cu = sum(p * q for p, q in zip(ab, ac)) / hypot(*ab)
pane = [(0, 0), (hypot(*ab), 0), (cu, (hypot(*ac) ** 2 - cu ** 2) ** 0.5)]    # A, B, C in plane coordinates
RADII = (1.5, 2.5, 3)


def rounded(corners, radii, grow=0):
    """Three lines and three tangent arcs around a counterclockwise triangle, grown outward by grow mm."""
    arcs = []
    for i, (px, py) in enumerate(corners):
        (ax, ay), (bx, by), r = corners[i - 1], corners[(i + 1) % 3], radii[i]
        la, lb = hypot(ax - px, ay - py), hypot(bx - px, by - py)
        ua, ub = ((ax - px) / la, (ay - py) / la), ((bx - px) / lb, (by - py) / lb)
        c = ua[0] * ub[0] + ua[1] * ub[1]                                 # cosine of the corner angle
        t, d = r * ((1 + c) / (1 - c)) ** 0.5, r * (2 / (1 - c)) ** 0.5   # tangent length, centre distance
        lw = hypot(ua[0] + ub[0], ua[1] + ub[1])
        w = ((ua[0] + ub[0]) / lw, (ua[1] + ub[1]) / lw)                  # bisector into the triangle
        o, k = (px + w[0] * d, py + w[1] * d), (r + grow) / r             # arc centre, growth of the radius
        arcs.append(((o[0] + (ua[0] * t - w[0] * d) * k, o[1] + (ua[1] * t - w[1] * d) * k),
                     (o[0] - w[0] * (r + grow), o[1] - w[1] * (r + grow)),
                     (o[0] + (ub[0] * t - w[0] * d) * k, o[1] + (ub[1] * t - w[1] * d) * k)))
    return [s for i, (a, m, b) in enumerate(arcs) for s in (('arc', a, m, b), ('line', b, arcs[(i + 1) % 3][0]))]


rest, glass = model.inlay('Glass', niche, model.outline('WindowOutline', window, rounded(pane, RADII)),
                          inset=0.3, thickness=0.8)
# Frame: a strip 0.35 mm proud around the pane, 0.5 to 2.2 mm outside its edge.
trim = model.raised_strip('Trim', rest, model.outline('TrimOutline', window,
                                                      rounded(pane, RADII, 2.2) + rounded(pane, RADII, 0.5)), 0.35)

# Door gap: a 0.3 mm groove along twelve points of the side, projected onto the body at every build.
body = model.groove('Body', rest, [(31, 10.5, 21.87), (31.02, 12.55, 22.71), (31.08, 14.59, 23.29),
                                   (31.19, 16.64, 23.64), (31.33, 18.68, 23.79), (31.52, 20.73, 23.73),
                                   (31.74, 22.77, 23.48), (32.01, 24.82, 23.01), (32.32, 26.86, 22.3),
                                   (32.67, 28.91, 21.28), (33.07, 30.95, 19.85), (33.5, 33, 17.73)], width=0.3)

# Colour: a dark lower band split on the +Z side; silver body, dark glass, black frame.
band = model.split_region('Band', body, model.outline('BandOutline', side, [
    ('line', (-23.75, 4), (43.75, 4)), ('arc', (43.75, 4), (46, 6.25), (43.75, 8.5)),
    ('line', (43.75, 8.5), (-23.75, 8.5)), ('arc', (-23.75, 8.5), (-26, 6.25), (-23.75, 4))]))
model.appearance(body, (200, 204, 210))
model.appearance(band, (48, 50, 56))
model.appearance(glass, (40, 62, 84))
model.appearance(trim, (24, 24, 26))
