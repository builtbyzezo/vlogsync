import copy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import weekly_vlog_export as weekly

draft = weekly.exports.draft


def matrix(angle, width, height, *, translated=True):
    one = 65536
    a,b,c,d,x,y = {
        0:(one,0,0,one,0,0),
        90:(0,-one,one,0,0,width*one),
        180:(-one,0,0,-one,width*one,height*one),
        270:(0,one,-one,0,height*one,0),
    }[angle%360]
    if not translated:
        x=y=0
    return dict(side_data_type='Display Matrix',rotation=angle,
                displaymatrix=f'00000000: {a} {b} 0\n00000001: {c} {d} 0\n00000002: {x} {y} 1073741824')


def media(width,height,angle=0,**changes):
    result = dict(codec_type='video',codec_name='hevc',pix_fmt='yuv420p',
                  width=width,height=height,start_pts=0,duration_ts=60060,
                  time_base='1/30000',avg_frame_rate='30000/1001',sample_aspect_ratio='1:1',
                  r_frame_rate='30000/1001',nb_frames=60,color_space='bt709',
                  color_transfer='bt709',color_primaries='bt709')
    if angle:
        result['side_data_list'] = [matrix(angle,width,height)]
    return dict(streams=[result|changes],format={'duration':'2.002'})


class LandscapeRotationTests(unittest.TestCase):
    def probe(self,metadata,*,external=False):
        with TemporaryDirectory() as directory:
            source = Path(directory)/'fixture.mp4'
            original = b'unchanged source fixture'
            source.write_bytes(original)
            result = draft.probe(source,None,metadata=metadata,external=external)
            self.assertEqual(source.read_bytes(),original)
            return result

    def test_displayed_portraits_turn_into_landscape(self):
        for width,height,angle,turn in (
            (3840,2160,-90,-90),(1920,1080,90,90),(1920,1080,270,-90),
            (1080,1920,0,90),(2160,3840,180,90),(720,1280,0,90),
        ):
            with self.subTest(width=width,height=height,angle=angle):
                source = self.probe(media(width,height,angle))
                self.assertEqual(source['rotation'],turn)
                self.assertAlmostEqual(source['scale'],16/9)
                self.assertEqual(source['duration'],2_002_000)

    def test_metadata_and_coded_landscape_receive_no_extra_turn(self):
        for width,height,angle in ((1920,1080,0),(1920,1080,180),(1080,1920,-90)):
            with self.subTest(width=width,height=height,angle=angle):
                source = self.probe(media(width,height,angle))
                self.assertEqual(source['rotation'],0)
                self.assertEqual(source.get('scale',1),1)

    def test_uniform_portrait_fill_and_external_rotation(self):
        source = self.probe(media(900,1200,codec_name='h264'),external=True)
        self.assertAlmostEqual(source['scale'],16/9)
        video = media(1920,1080)
        video['streams'][0]['side_data_list'] = [matrix(90,1920,1080,translated=False)]
        self.assertEqual(self.probe(video,external=True)['rotation'],90)
        self.assertEqual(self.probe(media(1920,1080,-90,pix_fmt='yuv420p10le'))['rotation'],-90)

    def test_conflicting_or_unqualified_media_stays_on_hold(self):
        for metadata,message in (
            (media(3840,2160,-90,tags={'rotate':'90'}),'Conflicting'),
            (media(3840,2160,-90,color_transfer='smpte2084'),'Unqualified rotated'),
            (media(3840,2160,-90,pix_fmt='yuv444p'),'Unqualified rotated'),
        ):
            with self.subTest(message=message):
                with self.assertRaisesRegex(RuntimeError,message):
                    self.probe(metadata)

    def test_both_capcut_draft_representations_preserve_same_transform(self):
        source = self.probe(media(3840,2160,-90))
        template = dict(clip={'rotation':0,'scale':{'x':1,'y':1}},uniform_scale={'value':1})
        primary, mini = copy.deepcopy(template),copy.deepcopy(template)
        for entry in (primary,mini):
            draft.apply_landscape_transform(entry,source)
            self.assertTrue(draft.matches_transform(entry,source))
            self.assertAlmostEqual(entry['uniform_scale']['value'],16/9)
        mini['clip']['scale']['x'] = 1
        self.assertFalse(draft.matches_transform(mini,source))
