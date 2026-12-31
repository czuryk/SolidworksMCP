"""typed_list (automation/com_lists.py): the faces of a body and the bodies of a part in their typed interface with one
QueryInterface instead of one for each (3 ms: 3.8 s for a hull of 1177 faces, twice in every edit)."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from solidworks_mcp.automation import com_lists, com_utils


class PyIDispatch:
    """Stands for the raw pointer of pywin32 (typed_list knows it by the name of its type)."""

    def __init__(self, numbers):
        self.numbers, self.asked = numbers, 0

    def GetIDsOfNames(self, name):
        self.asked += 1
        return self.numbers[name]


class IFace2:
    """Stands for the generated class: wrapping asks the object for the interface."""
    queried = 0

    def __init__(self, raw):
        type(self).queried += 1
        self.__dict__['_oleobj_'] = PyIDispatch(NUMBERS)


class Dynamic:
    def __init__(self, raw):
        self._oleobj_ = raw


NUMBERS = {'GetTessTriangles': 21, 'GetTessNorms': 22}


def wrap(item, interface):
    assert interface == 'IFace2'
    return IFace2(item)


class TypedListTests(unittest.TestCase):
    def setUp(self):
        IFace2.queried = 0
        patcher = patch.dict(com_lists._kinds, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_question_for_the_whole_array(self):
        faces = [Dynamic(PyIDispatch(NUMBERS)) for _ in range(20)]
        found = com_lists.typed_list(tuple(faces), 'IFace2', tuple(NUMBERS), wrap)
        self.assertEqual((len(found), IFace2.queried, {type(item) for item in found}), (20, 1, {IFace2}))
        self.assertEqual([item._oleobj_ for item in found], [face._oleobj_ for face in faces])
        self.assertEqual([face._oleobj_.asked for face in faces], [2] + [0] * 19)
        raw = [face._oleobj_ for face in faces]                     # as IDispatch.Invoke answers them
        for count in (20, 1):                                       # the next arrays of that kind ask nothing at all
            again = com_lists.typed_list(raw[:count], 'IFace2', tuple(NUMBERS), wrap)
            self.assertEqual([item._oleobj_ for item in again], raw[:count])
        self.assertEqual((IFace2.queried, raw[0].asked), (1, 2))

    def test_other_numbers_ask_every_object(self):
        faces = [Dynamic(PyIDispatch({**NUMBERS, 'GetTessNorms': 7})) for _ in range(12)]
        self.assertEqual(len(com_lists.typed_list(faces, 'IFace2', tuple(NUMBERS), wrap)), 12)
        self.assertEqual(IFace2.queried, 12)
        IFace2.queried = 0
        com_lists.typed_list(faces, 'IFace2', ('GetTessTriangles',), wrap)       # only what the caller uses counts
        self.assertEqual(IFace2.queried, 1)
        com_lists._kinds.clear()
        del faces[0]._oleobj_.numbers['GetTessTriangles']                        # the member is unknown to the object
        for _ in range(2):                                                       # a refusal is not remembered
            IFace2.queried = 0
            com_lists.typed_list(faces, 'IFace2', ('GetTessTriangles',), wrap)
            self.assertEqual(IFace2.queried, 12)

    def test_the_faces_of_a_body_as_they_came(self):
        faces = tuple(PyIDispatch(NUMBERS) for _ in range(10))

        class Pointer(PyIDispatch):
            def Invoke(self, number, *rest):
                return faces if number == 5 and rest[-1] is True else None
        Pointer.__name__ = 'PyIDispatch'
        body = Dynamic(Pointer({'GetFaces': 5}))
        found = com_lists.body_faces(body, ('GetTessNorms',), wrap)
        self.assertEqual(([item._oleobj_ for item in found], IFace2.queried), (list(faces), 1))
        double = SimpleNamespace(GetFaces=lambda: ['a', 'b'])
        self.assertEqual(com_lists.body_faces(double, ('GetTessNorms',), lambda item, name: item), ['a', 'b'])

    def test_the_solid_bodies_of_a_part(self):
        numbers = {name: number for number, name in enumerate(com_lists.BODY_MEMBERS, 1)}
        bodies = tuple(PyIDispatch(numbers) for _ in range(3))

        class Pointer(PyIDispatch):
            def Invoke(self, number, locale, flags, result, kind, visible):
                assert (number, result, kind, visible) == (8, True, 0, False), 'the solid bodies, hidden ones too'
                return bodies
        Pointer.__name__ = 'PyIDispatch'

        class IBody2(IFace2):
            def __init__(self, raw):
                self.__dict__['_oleobj_'] = raw
        with patch.object(com_lists, 'typed', lambda item, name: IBody2(item)):
            found = com_lists.solid_bodies(Dynamic(Pointer({'GetBodies2': 8})))
            self.assertEqual([item._oleobj_ for item in found], list(bodies))
            self.assertEqual({type(item) for item in found}, {IBody2})
            self.assertIsNone(com_lists.solid_bodies(Dynamic(Pointer({}))))         # an assembly has no such member
            self.assertIsNone(com_lists.solid_bodies(SimpleNamespace(GetBodies2=lambda *_: bodies)))    # a double
        with patch.object(com_lists, 'typed', lambda item, name: None), patch.dict(com_lists._kinds, clear=True):
            self.assertIsNone(com_lists.solid_bodies(Dynamic(Pointer({'GetBodies2': 8}))))     # no such interface
        bodies = None                                                                          # an empty part
        self.assertEqual(com_lists.solid_bodies(Dynamic(Pointer({'GetBodies2': 8}))), [])

    def test_the_telemetry_counts_bodies_without_wrapping_them(self):
        """Around every call of a tool that changes something: two counts of 401 bodies were 20 of the 26 s a script of
        0.8 s took on that part."""
        from contextlib import contextmanager
        from solidworks_mcp.automation import com_utils
        from solidworks_mcp.automation.base import SolidWorksAutomation
        bodies, asked, scopes = [PyIDispatch({}) for _ in range(401)], [], []

        class Pointer(PyIDispatch):
            def Invoke(self, number, locale, flags, result, kind, visible):
                asked.append((kind, visible, len(scopes)))
                return tuple(bodies)
        Pointer.__name__ = 'PyIDispatch'
        doc = Dynamic(Pointer({'GetBodies2': 8}))
        doc.GetFeatureCount, doc.SketchManager = 819, SimpleNamespace(ActiveSketch=None)
        automation = SolidWorksAutomation.__new__(SolidWorksAutomation)
        automation._sw_app = SimpleNamespace(ActiveDoc=doc)
        automation._get_doc_title = automation._get_doc_path = lambda item: 'pins'

        @contextmanager
        def scope(owner):
            scopes.append(owner)
            yield
            scopes.pop()
        with patch.object(com_utils, 'read_scope', scope):
            seen = automation._document_snapshot()
        self.assertEqual((seen['feature_count'], seen['solid_body_count'], seen['active_sketch']), (819, 401, None))
        self.assertEqual(asked, [(0, False, 1)])                # hidden ones too, inside one command
        self.assertEqual(sum(body.asked for body in bodies), 0)
        with patch.object(com_utils, 'read_scope', side_effect=RuntimeError('no command now')):
            self.assertEqual(automation._document_snapshot()['document'], 'pins')      # never fails the call
        self.assertEqual(com_lists.solid_body_count(SimpleNamespace(GetBodies2=lambda kind, visible: ('a', 'b'))), 2)
        self.assertEqual(com_lists.solid_body_count(SimpleNamespace(GetBodies2=lambda kind, visible: None)), 0)

    def test_the_loops_over_all_bodies(self):
        """list_bodies (47 s for 401 bodies) and the kernel check of get_model_context: typed bodies inside a command."""
        from contextlib import contextmanager
        from solidworks_mcp.automation import SolidWorksAutomation, model_inspection
        scopes, asked = [], []

        @contextmanager
        def scope(owner):
            scopes.append(owner)
            yield
            scopes.pop()

        class Faults(PyIDispatch):
            def __init__(self, count):
                super().__init__({'Count': 1})
                self.count = count

            def Invoke(self, number, *rest):
                return self.count

        class Raw(PyIDispatch):
            def Invoke(self, number, *rest):
                return Faults(2 if self.numbers.get('faulty') else 0)
        Faults.__name__ = Raw.__name__ = 'PyIDispatch'

        class Body(SimpleNamespace):
            def GetFaceCount(self):
                asked.append(len(scopes))
                return 6

            def GetBodyBox(self):
                return [0., 0., 0., .01, .02, .03]
        bodies = [Body(Name=name, Visible=name != 'Hidden', _oleobj_=Raw({'Check3': 3, 'faulty': name == 'Bad'}))
                  for name in ('Box', 'Hidden', 'Bad')]
        wanted = []

        def found(doc, kind=0, visible_only=False):
            wanted.append(visible_only)
            return [body for body in bodies if body.Visible or not visible_only]
        automation = SolidWorksAutomation.__new__(SolidWorksAutomation)
        automation._require_part = lambda: ('doc', None)
        automation._get_solid_bodies = lambda *_: self.fail('the untyped bodies are not asked')
        automation._units = SimpleNamespace(from_meters=lambda value, unit: value * 1000., default_unit=SimpleNamespace(value='mm'))
        wrapped = []

        def wrap_(item, name):
            if name == 'IFaultEntity':
                wrapped.append(item)
                return SimpleNamespace(ErrorCode=lambda index: 20)
            return item
        with patch.object(com_lists, 'solid_bodies', found), patch.object(com_utils, 'read_scope', scope), \
                patch.object(model_inspection, 'typed', wrap_):
            listed = automation.list_bodies()['data']
            self.assertEqual([(item['name'], item['visible'], item['bbox']['max']) for item in listed['bodies']],
                             [('Box', True, [10., 20., 30.]), ('Hidden', False, [10., 20., 30.]), ('Bad', True, [10., 20., 30.])])
            self.assertEqual(automation.list_bodies(include_hidden=False)['data']['count'], 2)
            self.assertEqual(set(asked), {1})                       # every read inside one command
            brief = model_inspection.kernel_fault_brief(automation, 'doc')
            self.assertEqual(automation._context_kernel_faults('doc')['kernel_check']['checked_bodies'], 3)
        self.assertEqual(brief, [{'body': 'Bad', 'count': 2, 'codes': ['swFaceBadLoops']}])
        self.assertEqual((wanted[:2], len(wrapped)), ([False, True], 2))    # the answer of a sound body is not wrapped

    def test_the_state_of_a_part_reads_typed_bodies(self):
        from solidworks_mcp import server

        class Doc(SimpleNamespace):
            pass
        doc = Doc(GetFeatureCount=lambda: 3, GetUpdateStamp=lambda: 1, GetType=lambda: 1,
                  FeatureByPositionReverse=lambda index: None)
        body = lambda name, faces: SimpleNamespace(Name=name, GetFaceCount=lambda: faces, GetBodyBox=lambda: [0.] * 6)
        automation = SimpleNamespace(app=SimpleNamespace(ActiveDoc=doc), _get_doc_path=lambda d: 'C:/p.SLDPRT',
                                     _get_doc_title=lambda d: 'p')      # no reader of its own: it is not asked
        with patch.object(server, 'sw_automation', automation), \
                patch.object(com_lists, 'solid_bodies', lambda doc, kind=0: [body('Lid', 1)] if kind else [body('Box', 6)]):
            state = server._tree_state()
        self.assertEqual((state[2], state[5]), ({'Box': (6, (0.,) * 6)}, {'Lid': (1, (0.,) * 6)}))

    def test_test_doubles_and_empty_arrays(self):
        doubles = [object() for _ in range(30)]
        self.assertEqual(com_lists.typed_list(doubles, 'IFace2', ('GetTessNorms',), lambda item, name: item), doubles)
        self.assertEqual(com_lists.typed_list(None, 'IFace2', ('GetTessNorms',)), [])


class KeptInterfaceTests(unittest.TestCase):
    """A document is asked once for each of its interfaces: _find_feature did it for every name it looked up."""

    def setUp(self):
        IFace2.queried = 0
        classes = {name: type(name, (IFace2,), {}) for name in ('IPartDoc', 'IModelDoc2', 'IFeature', 'IModelDocExtension')}
        patcher = patch.object(com_utils, 'get_typed_module', return_value=SimpleNamespace(**classes))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_document_keeps_its_interfaces(self):
        doc = Dynamic(PyIDispatch(NUMBERS))
        first = com_utils.typed(doc, 'IPartDoc')
        self.assertIs(com_utils.typed(doc, 'IPartDoc'), first)
        self.assertEqual(type(com_utils.typed(doc, 'IModelDoc2')).__name__, 'IModelDoc2')
        self.assertIsNot(com_utils.typed(Dynamic(PyIDispatch(NUMBERS)), 'IPartDoc'), first)     # another document
        feature = Dynamic(PyIDispatch(NUMBERS))
        self.assertIsNot(com_utils.typed(feature, 'IFeature'), com_utils.typed(feature, 'IFeature'))

    def test_an_object_that_has_the_interface_is_not_asked_again(self):
        feature = com_utils.typed(Dynamic(PyIDispatch(NUMBERS)), 'IFeature')
        IFace2.queried = 0
        self.assertIs(com_utils.typed(feature, 'IFeature'), feature)
        self.assertIsNot(com_utils.typed(feature, 'IModelDoc2'), feature)
        self.assertIs(com_utils.typed(feature._oleobj_, 'IFeature')._oleobj_.numbers, NUMBERS)      # a raw pointer is

    def test_an_interface_nobody_has_is_none(self):
        self.assertIsNone(com_utils.typed(SimpleNamespace(), 'IPartDoc'))                       # a test double
        self.assertIsNone(com_utils.typed(object(), 'IPartDoc'))
        self.assertIsNone(com_utils.typed(Dynamic(PyIDispatch(NUMBERS)), 'IAssemblyDoc'))       # not in this module

    def test_the_extension_is_read_once(self):
        class Doc(Dynamic):
            reads = 0

            @property
            def Extension(self):
                type(self).reads += 1
                return Dynamic(PyIDispatch(NUMBERS))
        doc = Doc(PyIDispatch(NUMBERS))
        first = com_utils.document_extension(doc)
        self.assertIs(com_utils.document_extension(doc), first)
        self.assertEqual((Doc.reads, type(first).__name__), (1, 'IModelDocExtension'))
        double = SimpleNamespace(Extension=Dynamic(PyIDispatch(NUMBERS)))
        self.assertIsNot(com_utils.document_extension(double), com_utils.document_extension(double))


if __name__ == '__main__':
    unittest.main()
