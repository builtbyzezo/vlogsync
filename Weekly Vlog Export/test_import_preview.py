import argparse
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import weekly_vlog_export as weekly

camera = weekly.camera
DAY = '2030-04-03'
LATER = '2030-04-04'


class ImportPreviewTests(unittest.TestCase):
    def setUp(self):
        resources = self.enterContext(ExitStack())
        root = Path(resources.enter_context(TemporaryDirectory()))
        self.camera = root/'camera'
        self.camera.mkdir()
        self.review = root/'review.json'
        self.decisions = root/'reviewed-days.json'
        self.review.write_text('{"groups":[]}',encoding='utf-8')
        self.assignments = resources.enter_context(patch.object(camera,'day_assignments_path',return_value=self.decisions))
        resources.enter_context(patch.object(weekly.exports,'REVIEW',self.review))
        resources.enter_context(patch.object(weekly,'MANAGER_ROOT',None))
        resources.enter_context(patch.object(weekly,'PILOT_WORKSPACE',None))
        resources.enter_context(patch.object(weekly.extra_footage,'discover',return_value=({},[])))
        resources.enter_context(patch.object(weekly,'audited_capcut_masters',return_value={}))
        self.publications = resources.enter_context(patch.object(weekly,'weekly_publications',return_value=({},{})))
        resources.enter_context(patch.object(camera,'parse_clip',side_effect=self.parse))

    def parse(self,path,**_):
        return camera.Clip(path,camera.filename_time(path),camera.sampled_id(path))

    def record(self,name):
        path = self.camera/name
        path.write_bytes(name.encode())
        return self.parse(path)

    def groups(self):
        return weekly.choose_groups(self.camera,argparse.Namespace(start=None,end=None))

    def test_verified_history_survives_format(self):
        name = 'VID_20300403_150000_001.mp4'
        saved = dict(vlog_date=DAY,label='Historical',clips=[
            dict(path=name,start=DAY+'T15:00:00',identity='old-source')])
        weekly.save(self.review,dict(groups=[saved]))
        self.publications.return_value=({('old-source',):{'Master':{},'Proxy':{}}},{})
        self.assertEqual(self.groups(),([],[],[DAY],[]))
        self.publications.return_value=({('old-source',):{'Master':{}}},{})
        pending, held, completed, _ = self.groups()
        self.assertEqual((pending,completed),([],[]))
        self.assertIn('no verified master and proxy',held[0][1])
        self.publications.return_value=({('old-source',):{'Master':{},'Proxy':{}}},{})
        self.record(name)
        _, held, completed, _ = self.groups()
        self.assertFalse(completed)
        self.assertIn('different recording identity',held[0][1])

    def test_overnight_membership_is_reviewable_and_bound_to_identity(self):
        before = self.record('VID_20300403_235900_001.mp4')
        overnight = self.record('VID_20300404_000500_002.mp4')
        after = self.record('VID_20300404_140000_003.mp4')
        pending, held, completed, choices = self.groups()
        self.assertEqual((pending,completed),([],[]))
        self.assertEqual({row[0] for row in held},{DAY,LATER})
        self.assertEqual(choices,[dict(name=overnight.path.name,identity=overnight.identity,dates=[DAY,LATER])])
        weekly.save(self.decisions,{overnight.path.name:dict(identity=overnight.identity,date=DAY)})
        pending, held, _, choices = self.groups()
        self.assertFalse(held or choices)
        actual = {day:[clip['identity'] for clip in clips] for day,clips,*_ in pending}
        self.assertEqual(actual,{DAY:[before.identity,overnight.identity],LATER:[after.identity]})
        overnight.path.write_bytes(b'different bytes')
        _, held, _, _ = self.groups()
        self.assertEqual({row[0] for row in held},{DAY,LATER})

    def test_reservations_stop_before_writing_when_preview_has_exceptions(self):
        with self.assertRaisesRegex(RuntimeError,'Resolve the import exceptions'):
            weekly.reserve_numbered({'held':[(DAY,'check')]},{})

    def test_changed_number_proposals_never_update_the_ledger(self):
        ledger = dict(last_assigned=dict(number=12,recording_date='2030-04-02'),assignments=[])
        with (patch.object(weekly,'MANAGER_ROOT',self.camera),
              patch.object(weekly.numbering,'read',return_value=ledger),
              patch.object(weekly,'save') as save):
            first_plan = dict(projects=[dict(date=DAY,identities=['recording'])],held=[])
            with self.assertRaisesRegex(RuntimeError,'Vlog numbers changed'):
                weekly.reserve_numbered(first_plan,{DAY:12})
            save.assert_not_called()
