"""A tool of the server for a raw SolidWorks call a script makes; COM-free.

An agent imported STL files with ISldWorks.LoadFile4. The first call answered None,
the second one worked, and the parts had no mesh the assembly checks could measure; import_file had been there all along.
"""

from __future__ import annotations

import ast

IMPORT = ('expert_tools call import_file(path=<file>, save_as=<new .SLDPRT>) opens STEP, IGES, Parasolid and meshes without '
          'dialogs, says what is wrong with the bodies and keeps a mesh beside the part, by which the checks of an '
          'assembly measure it; LoadFile4 answers None when a dialog or an open file stops it')
TIPS = {'LoadFile4': IMPORT, 'LoadFile3': IMPORT, 'LoadFile2': IMPORT}


def tips(source):
    """[{call, line, use}] for the first call of each kind in the text of a script; [] when there is none or the text
    does not parse."""
    try:
        tree = ast.parse(source or '')
    except (SyntaxError, ValueError):
        return []
    found, told = [], set()
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)]
    for node in sorted(calls, key=lambda item: (item.lineno, item.col_offset)):
        use = TIPS.get(node.func.attr)
        if use and use not in told:
            told.add(use)
            found.append({'call': node.func.attr, 'line': node.lineno, 'use': use})
    return found
