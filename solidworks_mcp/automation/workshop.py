"""The expert tools of 6.46.0rc68 that show, move, route, measure and pack.

One thin method per tool: the work is in the module it names, imported when it is called.
"""

from __future__ import annotations

from functools import wraps

from ..shape_program import ProgramError


def answered(method):
    """(data, message) of a tool as its answer; a refusal as an error of its code."""
    @wraps(method)
    def call(self, *args, **kwargs):
        try:
            data, message = method(self, *args, **kwargs)
        except ProgramError as exc:
            return self._error(exc.code, str(exc), details=exc.details or None, fix=getattr(exc, 'fix', None))
        return self._result(True, message, data=data)
    return call


def connected(self):
    """Connect to SolidWorks, or refuse as the connection does."""
    if not self.is_connected:
        found = self.connect()
        if not found.get('success'):
            error = (found.get('data') or {}).get('error') or {}
            raise ProgramError(error.get('code') or 'NOT_CONNECTED', found.get('message') or 'SolidWorks is not connected')


class WorkshopOperations:
    @answered
    def drive_mate(self, document_path, mate, values, step=None, views=None, cameras=None, directory=None, width=900,
                   display='current', hide=None, keep=False, expected_revision=None):
        """Move an open assembly by a distance or an angle mate and back."""
        from .drive_tool import drive_assembly
        connected(self)
        return drive_assembly(self, document_path, mate, values, step, views, cameras, directory, width, display, hide,
                              keep, expected_revision)

    @answered
    def set_part_color(self, rgb=None, transparency=None, parts=None, assembly=None, look=None, exclude=None,
                       components='same', save=True, dry_run=False):
        """One colour for whole parts, named or all of an assembly."""
        from .part_color import set_part_color
        connected(self)
        return set_part_color(self, rgb, transparency, parts, assembly, look, exclude, components, save, dry_run)

    @answered
    def export_print_set(self, directory, items=None, assembly=None, parts=None, exclude=None, frame='print', table=None,
                         deviation_mm=.02, retire='Obsolete', retire_others=False, adopt=False, skip_failed=False,
                         dry_run=False):
        """One folder of print STL for a set of parts, replaced as the parts change."""
        from .print_set import export_print_set
        connected(self)
        return export_print_set(self, directory, items, assembly, parts, exclude, frame, table, deviation_mm, retire,
                                retire_others, adopt, skip_failed, dry_run)

    @answered
    def identify_print(self, file, directories=None):
        """Which parts and versions lie in a slicer project, a 3MF or an STL."""
        from ..print_identity import identify_print
        return identify_print(file, directories)

    @answered
    def pack_and_go(self, document_path, directory, keep_folders=True, root=None, drawings=False, also=None, dry_run=False):
        """A document and everything it refers to copied into a new folder."""
        from .pack_go import pack_and_go
        connected(self)
        return pack_and_go(self, document_path, directory, keep_folders, root, drawings, also, dry_run)

    @answered
    def route_hose(self, start, end, diameter, min_bend_radius=None, length=None, obstacles=None, clearance=0., grip=0.):
        """The shape, length and tightest bend of a hose between two ports, and its gap to the parts around it."""
        from .hose_route import route_hose
        return route_hose(start, end, diameter, min_bend_radius, length, obstacles, clearance, grip)

    @answered
    def solve_camera(self, points, image=None, size_px=None, kind='auto', cropped=False, lens=False, save_path=None,
                     directory=None):
        """The camera of a photograph from points known on the model."""
        from .photo_tools import solve_camera
        return solve_camera(points, image, size_px, kind, cropped, lens, save_path, directory)

    @answered
    def overlay_model(self, image, documents, camera=None, camera_path=None, fill=.18, width=1600, directory=None):
        """The visible edges of parts and assemblies drawn over a photograph."""
        from .photo_tools import overlay_model
        return overlay_model(image, documents, camera, camera_path, fill, width, directory)

    @answered
    def photo_to_model(self, px, camera=None, camera_path=None, plane=None, documents=None):
        """Where the lines of sight through pixels of a photograph meet a plane or the model."""
        from .photo_tools import photo_to_model
        return photo_to_model(px, camera, camera_path, plane, documents)

    @answered
    def blueprint(self, name, image=None, view=None, points=None, fit='auto', window=None, documents=None, max_gap_mm=1.,
                  min_length_mm=2., refine=False, width=1600, directory=None):
        """A scanned drawing straightened by points, shown in a window of mm and compared with the edges of the model."""
        from .photo_tools import blueprint
        return blueprint(name, image, view, points, fit, window, documents, max_gap_mm, min_length_mm, refine, width,
                         directory)

    @answered
    def mesh_geometry(self, mode, reference_mesh=None, transform=None, documents=None, zone=None, plane=None, axis='Z',
                      at=None, points=24, near=None, types=None, faces=None, limit=40, min_area_mm2=1., tolerance_mm=None,
                      max_clearance_mm=1., save_path=None):
        """Numbers for a shape program from a mesh: faces, sections, stations, holes and pins, mating places, overlaps."""
        from .mesh_tools import mesh_geometry
        return mesh_geometry(mode, reference_mesh, transform, documents, zone, plane=plane, axis=axis, at=at, points=points,
                             near=near, types=types, faces=faces, limit=limit, min_area_mm2=min_area_mm2,
                             tolerance_mm=tolerance_mm, max_clearance_mm=max_clearance_mm, save_path=save_path)

    @answered
    def print_check(self, mode, document_path=None, source=None, code=None, code_path=None, parameters=None, mesh_path=None,
                    units='mm', bodies=None, zone=None, min_mm=None, path=None, depth_mm=.2, printability=None,
                    expected_revision=None):
        """Thin walls, narrow slots, rows of cut-outs and printability of a built part, a draft or a mesh file."""
        from .print_tools import print_check
        return print_check(self, mode, document_path, source, code, code_path, parameters, mesh_path, units, bodies, zone,
                           min_mm, path, depth_mm, printability, expected_revision)
