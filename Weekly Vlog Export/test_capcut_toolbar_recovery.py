from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from capcut_ui import CapCut
from desktop_controls import Box
import weekly_vlog_export as weekly


class ToolbarTests(unittest.TestCase):
    def setUp(self):
        self.ui = CapCut.__new__(CapCut)
        self.screen = Mock()
        self.screen.bounds = Box(0,0,1576,1051)
        self.screen.unique.return_value = Box(301,614,69,17)
        self.trash = Box(1346,616,37,14)
        self.sync = Box(1436,616,85,14)

    def test_visible_sync_survives_the_old_two_times_crop_returning_zero(self):
        self.screen.matches.side_effect = lambda label,**_: [self.trash] if label=='Trash' else []
        sync_area = Box(1383,587,193,67)

        def crop(label, area, scale):
            self.assertEqual((label,area),('Project Sync',sync_area))
            return [self.sync] if scale==3 else []

        self.screen.enlarged_matches.side_effect = crop
        point, field = self.ui.search_controls(self.screen)
        self.assertEqual(point,(1228,623))
        self.assertLess(field.x+field.w,self.trash.x)
        self.screen.click.assert_not_called()

    def test_full_window_read_uses_both_anchors_without_crop(self):
        self.screen.matches.side_effect = lambda label,**_: [{'Trash':self.trash,'Project Sync':self.sync}[label]]
        self.ui.search_controls(self.screen)
        self.screen.enlarged_matches.assert_not_called()

    def test_ambiguous_sync_holds_instead_of_trying_another_read_or_click(self):
        self.screen.matches.side_effect = lambda label,**_: (
            [self.trash] if label=='Trash' else [self.sync,Box(1418,614,70,14)])
        with self.assertRaisesRegex(RuntimeError,'Project Sync.*2 matches'):
            self.ui.search_controls(self.screen)
        self.screen.enlarged_matches.assert_not_called()
        self.screen.click.assert_not_called()

    def test_misaligned_anchors_cannot_select_search(self):
        self.screen.matches.side_effect = lambda label,**_: (
            [self.trash] if label=='Trash' else [Box(1436,590,85,14)])
        with self.assertRaisesRegex(RuntimeError,'out of alignment'):
            self.ui.search_controls(self.screen)
        self.screen.click.assert_not_called()

    def test_existing_export_dialog_blocks_new_journal(self):
        self.ui.windows = Mock(side_effect=lambda label: label=='Export-Window fixture')
        self.ui.exporter = SimpleNamespace(ROOT=Mock())
        with self.assertRaisesRegex(RuntimeError,'export dialog is open'):
            self.ui.verify_empty_import_queue({'projects':[{'title':'Window fixture'}]})
        self.ui.exporter.ROOT.glob.assert_not_called()


class JournalRecoveryTests(unittest.TestCase):
    def test_focus_change_rechecks_the_setup_before_submission(self):
        screen = Mock(bounds=Box(0,0,640,500))
        screen.check.side_effect = (RuntimeError('CapCut lost focus or moved before input. No action sent.'),
                                    None,None)
        ui = Mock()
        ui.prepare_export.return_value = screen
        with patch.object(weekly.time,'sleep'):
            self.assertIs(weekly.prepare_native_export(ui,{'date':'2030-04-03'},'Master',Path('out')),screen)
        self.assertEqual(ui.prepare_export.call_count,2)
        self.assertEqual(screen.button.call_count,1)
        screen.click.assert_not_called()

    def test_missing_journal_requires_an_uncrossed_submission_boundary(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            base = root/'Production-fixture'
            base.mkdir()
            plan = dict(projects=[dict(date='2030-04-03',output_stem='Vlog 9')])
            with patch.object(weekly.exports,'target',side_effect=lambda date,role: root/role/'Vlog 9.mp4'):
                weekly.require_pristine_run(base,plan,root)
                receipt = base/'2030-04-03-Master-trigger.json'
                receipt.touch()
                with self.assertRaisesRegex(RuntimeError,'export evidence exists'):
                    weekly.require_pristine_run(base,plan,root)
                receipt.unlink()
                output = root/'Proxy'/'Vlog 9.mp4'
                output.parent.mkdir()
                output.touch()
                with self.assertRaisesRegex(RuntimeError,'export evidence exists'):
                    weekly.require_pristine_run(base,plan,root)
                plan['projects'][0]['existing'] = {'Proxy':{'path':str(output)}}
                weekly.require_pristine_run(base,plan,root)
                snapshot = root/'Records'/'Recovery snapshots'/base.name/'fixture.json'
                snapshot.parent.mkdir(parents=True)
                snapshot.touch()
                with self.assertRaisesRegex(RuntimeError,'export evidence exists'):
                    weekly.require_pristine_run(base,plan,root)
