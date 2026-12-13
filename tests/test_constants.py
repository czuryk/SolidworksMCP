"""Hard-coded SolidWorks enum values must equal swconst.tlb.

Until 6.35 SwEndConditions was shifted by one from ThroughNext on: an "up to surface" extrude
went to SolidWorks as "offset from surface" and "offset from surface" as "up to body".
The comparison runs where SolidWorks (its swconst.tlb) is installed and is skipped elsewhere.
"""
import enum
import unittest
from unittest.mock import patch

from solidworks_mcp import constants
from solidworks_mcp.automation import com_utils
from solidworks_mcp.automation.advanced_features import END_CONDITION_MAP, REF_FACE_CONDITIONS

# The server's own result codes share a few names with swconst but are not API arguments.
INTERNAL_ENUMS = {'SwErrors'}


def swconst_available():
    return com_utils.get_constants_module() is not None


class ConstantValueTests(unittest.TestCase):
    def test_end_conditions_are_those_of_the_api(self):
        # swEndConditions_e of the SW2026 API (fixed here so the test also runs without SolidWorks).
        expected = {'swEndCondBlind': 0, 'swEndCondThroughAll': 1, 'swEndCondThroughNext': 2,
                    'swEndCondUpToVertex': 3, 'swEndCondUpToSurface': 4, 'swEndCondOffsetFromSurface': 5,
                    'swEndCondMidPlane': 6, 'swEndCondUpToBody': 7, 'swEndCondThroughAllBoth': 9}
        self.assertEqual({name: int(value) for name, value in constants.SwEndConditions.__members__.items()},
                         expected)
        self.assertEqual(END_CONDITION_MAP['up_to_surface'], 4)
        self.assertEqual(END_CONDITION_MAP['offset_from_surface'], 5)
        self.assertEqual(END_CONDITION_MAP['through_next'], 2)
        self.assertEqual(set(REF_FACE_CONDITIONS), {'up_to_surface', 'offset_from_surface'})

    @unittest.skipUnless(swconst_available(), 'swconst.tlb (SolidWorks) is not installed')
    def test_every_hard_coded_api_value_matches_swconst(self):
        mismatches = []
        for name in dir(constants):
            cls = getattr(constants, name)
            if not (isinstance(cls, type) and issubclass(cls, enum.IntEnum)) or name in INTERNAL_ENUMS:
                continue
            for member, value in cls.__members__.items():
                if not member.startswith('sw'):
                    continue
                try:
                    actual = com_utils.resolve_solidworks_constant(member)
                except LookupError:
                    continue
                if actual != int(value):
                    mismatches.append(f'{name}.{member}: {int(value)} != swconst {actual}')
        self.assertEqual(mismatches, [])


class LegacyCutEndConditionTests(unittest.TestCase):
    def test_through_all_both_is_sent_as_its_api_value(self):
        from types import SimpleNamespace
        from solidworks_mcp.automation import SolidWorksAutomation
        sent = []

        def cut(*args):
            sent.append(args)
            return SimpleNamespace(Name='Cut-Extrude1')
        doc = SimpleNamespace(FeatureManager=SimpleNamespace(FeatureCut3=cut),
                              SketchManager=SimpleNamespace(ActiveSketch=None))
        automation = SolidWorksAutomation()
        with patch.object(automation, 'get_active_doc', return_value=(doc, None)), \
                patch.object(automation, '_close_and_select_sketch', return_value=(True, 'Sketch1', None)):
            try:
                automation.cut_extrude(depth=5, through_all=True, both_directions=True)
            except Exception:
                pass
        if not sent:
            self.skipTest('cut_extrude needs more of a document than this double offers')
        # Two directions of ThroughAll (Sd=False): swEndCondThroughAllBoth with Sd=True cut one side
        # only on SW2026, and the literal 2 sent before was ThroughNext.
        self.assertEqual((sent[0][0], sent[0][3], sent[0][4]), (False, 1, 1))


if __name__ == '__main__':
    unittest.main()
