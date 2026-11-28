import copy
import unittest
from soundtrack import candidates,replace_audio,sources

def fixture():
    return {"materials":{"audios":[{"id":"m","name":"Score","type":"extract_music","path":"original.mp3","duration":10},
                                   {"id":"m2","name":"Score","type":"extract_music","path":"original.mp3","duration":10},
                                   {"id":"fx","type":"sound","path":"dialogue.wav","duration":10}]},
            "tracks":[{"type":"audio","segments":[{"material_id":"m","source_timerange":{"start":2,"duration":4},
                       "target_timerange":{"start":5,"duration":4},"volume":.7,"fade":2,
                       "common_keyframes":[{"offset":2,"value":.5}]},
                       {"material_id":"m2","source_timerange":{"start":1,"duration":3}},
                       {"material_id":"fx","volume":1.0}]},
                      {"type":"video","segments":[{"material_id":"video","volume":1.0}]}]}

class SoundtrackTests(unittest.TestCase):
    def test_original_is_default_and_no_op(self):
        d=fixture(); original=copy.deepcopy(d)
        self.assertEqual(candidates(d),[{"id":"m","name":"Score","placements":2}])
        self.assertEqual(d,original)

    def test_repeated_music_preserves_all_timeline_fields(self):
        d=fixture(); original=copy.deepcopy(d)
        self.assertEqual(replace_audio(d,"m","replacement.mp3",6),"original.mp3")
        self.assertEqual(d["tracks"],original["tracks"])
        self.assertEqual(d["materials"]["audios"][2],original["materials"]["audios"][2])
        self.assertEqual([x["path"] for x in d["materials"]["audios"][:2]],["replacement.mp3"]*2)

    def test_short_file_and_non_music_leave_document_intact(self):
        d=fixture(); original=copy.deepcopy(d)
        for selected,length in (("m",5),("fx",10)):
            with self.assertRaises(ValueError):
                replace_audio(d,selected,"replacement.mp3",length)
            self.assertEqual(d,original)

    def test_safe_shortcut(self):
        self.assertEqual(sources({"Spotify":"https://open.spotify.com"}),{"Spotify":"https://open.spotify.com"})
        for url in ("file:///c:/", "javascript:alert(1)", "https://user:password@example.org"):
            with self.assertRaises(ValueError):
                sources({"Site":url})

if __name__=="__main__":
    unittest.main()
