"""What the formula curves of a program cost SolidWorks, told before anything is built; COM-free (6.46.0rc68).

A curve by formula that follows a parameter takes 3.3 MB of SolidWorks, and with every new curve of its sketch SolidWorks
works out all such curves of that sketch again, 1.17 MB each: outlines of 4, 8, 16 and 26 such sides took 25, 69, 212 and
498 MB (SolidWorks 2026 SP2.1, 31.12.2026). None of it comes back before SolidWorks is restarted. Constant curves and
plain lines (plain_outlines) take next to nothing. Of 454 kept programs of real parts nine pass the limit
below, five parts with their earlier states: three versions of an arm with ten outlines of 40 sides that a parameter
only shifts (8-10 GB), a garage of 185 small sketches and a tray with a tongue of 120 sides (5 GB each).
"""

from __future__ import annotations

from .plain_outlines import planned as outline

MB_PER_CURVE, MB_PER_SOLUTION = 3.3, 1.17
WARN_GB = 4.
NAMED = 5                   # components named, the costliest first


def follows(curve):
    """Whether a planned curve follows a parameter (a dimension of the part) inside SolidWorks."""
    return any('@' in str(expression) for expression in curve.get('xyz') or ())


def sketch_cost(sketch):
    """(curves that follow a parameter, MB of SolidWorks) of one planned sketch."""
    curves = sketch.get('curves') or []
    if not any(map(follows, curves)) or outline(sketch):
        return 0, 0.
    found = solutions = 0
    for curve in curves:
        found += follows(curve)
        solutions += found
    return found, MB_PER_CURVE * found + MB_PER_SOLUTION * solutions


def forecast(specs):
    """{'memory_gb', 'curves', 'sketches', 'components', 'costliest'} of the planned recipes of a program."""
    curves = sketches = 0
    by_component = {}
    for spec in specs or ():
        for sketch in spec.get('sketches') or ():
            found, megabytes = sketch_cost(sketch)
            if not found:
                continue
            curves, sketches = curves + found, sketches + 1
            item = by_component.setdefault(spec['id'], [0, 0.])
            item[0] += found
            item[1] += megabytes
    costly = sorted(by_component.items(), key=lambda entry: (-entry[1][1], entry[0]))
    return {'memory_gb': round(sum(item[1] for item in by_component.values()) / 1024, 1), 'curves': curves,
            'sketches': sketches, 'components': [name for name, _cost in costly[:NAMED]],
            'costliest': [{'component': name, 'curves': found, 'memory_gb': round(megabytes / 1024, 2)}
                          for name, (found, megabytes) in costly[:NAMED]]}


def curves_warning(specs):
    """SOLIDWORKS_MEMORY_FORECAST of a program whose curves will take more than WARN_GB of SolidWorks, None otherwise."""
    use = forecast(specs)
    if use['memory_gb'] <= WARN_GB:
        return None
    return {'code': 'SOLIDWORKS_MEMORY_FORECAST', **use,
            'action': f"{use['curves']} sketch curves follow a parameter: SolidWorks will take about "
                      f"{use['memory_gb']:g} GB for them and give it back only when it is restarted. Where a parameter only "
                      'shifts an outline, draw it at a fixed place and move the body with model.place; for a polygon of '
                      "many sides take model.outline and model.extrude (model_api_lookup('pitfalls'), item 21)"}
