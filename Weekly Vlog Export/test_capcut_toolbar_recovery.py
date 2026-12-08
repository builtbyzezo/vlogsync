from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from capcut_ui import CapCut
from desktop_controls import Box, WindowChanged, WindowDisappeared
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

    def test_closed_popup_does_not_hide_the_remaining_qualified_home(self):
        self.ui.binary = Path('Qualified CapCut.exe')
        self.ui.exporter = SimpleNamespace(windows=lambda: [(10,1,'CapCut'),(20,1,'CapCut'),(30,2,'CapCut')])
        with (patch('capcut_ui.process_image',side_effect=lambda p:self.ui.binary if p==1 else Path('Other.exe')),
              patch('capcut_ui.rect',side_effect=(WindowDisappeared(),Box(0,0,1576,1051))) as rect,
              patch('capcut_ui.user') as user):
            user.GetForegroundWindow.return_value = 20
            self.assertEqual(self.ui.current_window('CapCut'),20)
            self.assertEqual(rect.call_count,2)

    def test_home_discards_a_capture_that_lost_focus_and_rechecks_labels(self):
        self.ui.environment_window = Mock(return_value=None)
        self.ui.current_window = Mock(return_value=20)
        self.ui.screen = Mock(side_effect=(WindowChanged(),self.screen))
        self.screen.matches.side_effect = lambda label: [label] if label in ('Projects','Create project') else []
        with patch('desktop_controls.time.sleep'):
            self.assertIs(self.ui.await_home(),self.screen)
        self.assertEqual(self.ui.screen.call_count,2)

    def test_search_waits_for_the_query_before_accepting_a_visible_project(self):
        unfiltered, filtered = Mock(),Mock()
        unfiltered.matches.return_value = []
        unfiltered.enlarged_matches.return_value = []
        filtered.matches.return_value = [Box(1000,619,86,13)]
        self.ui.home = Mock(side_effect=(unfiltered,filtered))
        row = Box(310,710,80,17)
        self.ui.home_row = Mock(return_value=[row])
        self.ui.project_open_point = Mock(return_value=(330,718))
        with patch('desktop_controls.time.sleep'):
            self.assertEqual(self.ui.await_search_result('Fixture title',Box(950,595,350,55)),
                             (filtered,(330,718)))
        self.ui.home_row.assert_called_once_with(filtered,'Fixture title')

    def test_offscreen_project_can_be_found_without_a_search_query(self):
        first, second = Mock(),Mock()
        first.bounds = Box(0,0,1576,1051)
        first.unique.return_value = Box(301,614,69,17)
        first.matches.side_effect = lambda label,**kw: [Box(380,666,31,12)]
        row = Box(380,721,80,17)
        self.ui.await_home = Mock(side_effect=(first,second))
        self.ui.home_row = Mock(side_effect=([],[row]))
        self.ui.project_open_point = Mock(return_value=(330,730))
        self.ui.search_query = Mock()
        with patch('capcut_ui.time.sleep'):
            self.assertEqual(self.ui.search('Fixture title'),(second,(330,730)))
        first.scroll.assert_called_once()
        self.ui.search_query.assert_not_called()
        first.click.assert_not_called()

    def test_scrolled_home_uses_the_toolbar_and_aligned_list_columns(self):
        labels = {'Projects':[Box(300,410,70,18)],'Name':[Box(375,466,32,13)],
                  'Size':[Box(1107,466,30,13)],'Duration':[Box(1250,466,48,13)],
                  'Trash':[Box(1346,411,38,13)]}
        self.screen.matches.side_effect = lambda name,**kw: labels.get(name,[])
        self.assertTrue(self.ui.is_home(self.screen))
        labels['Duration'] = [Box(1250,500,48,13)]
        self.assertFalse(self.ui.is_home(self.screen))


class JournalRecoveryTests(unittest.TestCase):
    def test_resume_reconciles_late_outputs_from_both_roles_before_ui(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            day = '2030-04-03'
            item = dict(date=day,title='Fixture project',output_stem='Vlog 1')
            plan = dict(projects=[item])
            state = dict(rounds={'Master':{day:dict(state='queued',title=item['title'],submitted=100)},'Proxy':{}})
            def target(date,role):
                return root/role/'Vlog 1.mp4'
            for role in ('Master','Proxy'):
                output = target(day,role)
                output.parent.mkdir()
                output.write_bytes(b'fixture')
                weekly.reliability.atomic(root/f'{day}-{role}-trigger.json',dict(path=str(output),timestamp=101))
            with (patch.object(weekly.exports,'target',side_effect=target),
                  patch.object(weekly,'save') as save,
                  patch.object(weekly,'output_info',return_value={}) as verify,
                  patch.object(weekly.time,'sleep'),
                  patch.object(weekly.time,'monotonic',side_effect=(0,0,13,13))):
                weekly.reconcile_saved_outputs(plan,state,root/'queue.json')
                self.assertEqual(verify.call_count,2)
                for role in ('Master','Proxy'):
                    self.assertEqual(state['rounds'][role][day]['state'],'complete')
                save.assert_called_once_with(root/'queue.json',state)

    def test_conflicting_receipt_protects_job_without_verifying_or_resubmitting(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            day = '2030-04-03'
            item = dict(date=day,title='Fixture project',output_stem='Vlog 1')
            state = dict(rounds={'Master':{},'Proxy':{}})
            output = root/'Vlog 1.mp4'
            output.write_bytes(b'foreign file')
            weekly.reliability.atomic(root/f'{day}-Master-trigger.json',
                                     dict(path=str(root/'other.mp4'),timestamp=101))
            with (patch.object(weekly.exports,'target',side_effect=lambda d,r: output if r=='Master' else root/'no.mp4'),
                  patch.object(weekly,'output_info') as verify):
                weekly.reconcile_saved_outputs(dict(projects=[item]),state,root/'queue.json',checkpoint=False)
            verify.assert_not_called()
            self.assertEqual(state['rounds']['Master'][day]['state'],'held')
            self.assertIn('receipt_issue',state['rounds']['Master'][day])
    def test_a_filtered_home_searches_for_the_exact_waiting_job(self):
        ui = Mock()
        ui.search.return_value = (Mock(),(326,704))
        ui.search.return_value[0].row_text.return_value = 'Fixture project Waiting to export...'
        ui.home_row.side_effect = ([],[Box(300,694,92,19)])
        plan = {'projects':[{'date':'2030-04-03','title':'Fixture project'}]}
        jobs = {'2030-04-03':{'state':'queued'}}
        with TemporaryDirectory() as directory:
            with patch.object(weekly.exports,'target',return_value=Path(directory)/'unwritten.mp4'):
                weekly.reconcile_native(plan,ui,jobs,'Master')
        ui.search.assert_called_once_with('Fixture project')
        ui.search.return_value[0].row_text.assert_called_once()
        self.assertEqual(jobs['2030-04-03']['state'],'queued')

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
