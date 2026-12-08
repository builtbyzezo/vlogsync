from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from phase1_control import ancillary_files, archive_ancillary, delivery_intact, preserved_ancillary
from wve_safety import identity


class CameraPreservationTests(unittest.TestCase):
    def test_date_archive_and_exclusions_and_two_copy_verification(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            volume = root/'camera'
            dcim = volume/'DCIM'
            camera = dcim/'Camera01'
            camera.mkdir(parents=True)
            photo = 'IMG_20300403_123456_003.jpg'
            for name in (photo,'movie.mp4','preview.lrv'):
                (camera/name).write_bytes(name.encode())
            misc = volume/'MISC'
            misc.mkdir()
            (misc/'settings.dat').write_bytes(b'camera metadata')
            assets = ancillary_files(volume,camera,{'movie.mp4'})
            self.assertEqual(assets,[f'DCIM/Camera01/{photo}','MISC/settings.dat'])
            permanent, local = root/'archive',root/'backup'
            for _ in range(2):
                archive_ancillary(volume,assets,permanent,local,today='2030-04-04')
            self.assertEqual(preserved_ancillary(volume,dcim,assets,permanent,local),assets)
            archived, = local.glob(f'*/Photos/2030-04-03/DCIM/Camera01/{photo}')
            archived.write_bytes(b'corrupt')
            self.assertEqual(preserved_ancillary(volume,dcim,assets,permanent,local),['MISC/settings.dat'])

    def test_delivery_stamp_and_legacy_checkpoint(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/'output.mp4'
            path.write_bytes(b'original')
            published = path.stat().st_mtime
            receipt = {'destination_signature':identity(path)}
            self.assertTrue(delivery_intact(path,receipt,published))
            self.assertTrue(delivery_intact(path,{},published))
            self.assertFalse(delivery_intact(path,{},published-10))
            path.write_bytes(b'changed size')
            self.assertFalse(delivery_intact(path,receipt,published))
