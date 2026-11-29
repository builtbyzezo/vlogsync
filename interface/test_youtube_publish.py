import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import youtube_api as wire
import youtube_publish as p

CHANNEL={"id":"UC"+"x"*22,"title":"Synthetic channel","uploads":"synthetic"}
ID="A1bcDEfGhI2"
DATE=dt.datetime(2030,3,1,tzinfo=p.UTC)
META=p.DEFAULTS|dict(title="Fixture video",made_for_kids=False,synthetic=False)

class FakeUpload:
    def __init__(self,lose=False):
        self.lose=lose
        self.begun=0
        self.accepted=0
        self.finished=False
        self.calls=[]
        self.metadata=None
    def begin(self,metadata,size):
        self.begun+=1
        self.metadata=metadata
        assert metadata["status"]["privacyStatus"]=="private" and "publishAt" not in metadata["status"]
        return "synthetic_session"
    def upload_chunk(self,s,size,data=b"",offset=None):
        self.calls.append((offset,len(data)))
        if self.finished: return 201,{},wire.encode(dict(id=ID))
        if offset is None:
            if self.lose: return 404,{},b""
            return 308,({"Range":f"bytes=0-{self.accepted-1}"} if self.accepted else {}),b""
        assert offset==self.accepted
        self.accepted+=len(data)
        if self.accepted==size:
            self.finished=True
            return 201,{},wire.encode(dict(id=ID))
        # Simulate an acknowledgement lost after the server commits the bytes.
        if self.accepted==4:
            raise wire.Hold("simulated disconnected socket")
        return 308,{"Range":f"bytes=0-{self.accepted-1}"},b""
    def inventory(self,_):
        return self.videos([ID],CHANNEL["id"]) if self.finished else []
    def videos(self,ids,_):
        return [dict(id=ID,snippet=self.metadata["snippet"]|{"channelId":CHANNEL["id"]},
                     status=dict(privacyStatus="private",uploadStatus="processed"),
                     processingDetails=dict(processingStatus="succeeded"))]

class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=p.Store(self.root/"state")
        self.file=self.root/"Vlog 1.mp4"
        self.file.write_bytes(b"0123456789")
        self.item=dict(name=self.file.name,stamp=p.stamp(self.file),sha256=p.sha(self.file),metadata=META,
                       publish_at="2030-03-20T22:00:00Z",thumbnail=None,thumbnail_sha=None)

    def test_daily_slots_preserve_wall_clock_and_skip_busy_days(self):
        busy=[dict(id=ID,status={"publishAt":"2030-03-10T19:00:00Z"})]
        slots=p.daily("2030-03-09","18:00","America/Toronto",2,busy,DATE)
        self.assertEqual(slots,["2030-03-09T23:00:00Z","2030-03-11T22:00:00Z"])

    def test_invalid_dst_slots_and_passed_start(self):
        for day, clock in (("2030-03-10","02:30"),("2030-11-03","01:30")):
            with self.assertRaisesRegex(ValueError,"skipped or ambiguous"):
                p.daily(day,clock,"America/Toronto",1,now=DATE)
        with self.assertRaises(wire.Hold):
            p.daily("2030-02-28","18:00","America/Toronto",1,now=DATE)

    def test_only_unambiguous_thumbnails_are_picked(self):
        (self.root/"Vlog 1 Thumbnail.png").write_bytes(b"fixture")
        self.assertEqual(p.discover(self.root)[0]["thumbnail"],"Vlog 1 Thumbnail.png")
        (self.root/"Vlog 1 Thumbnail.jpg").write_bytes(b"fixture")
        self.assertIsNone(p.discover(self.root)[0]["thumbnail"])
        with self.assertRaises(ValueError):
            p.owned_file(self.root,"../secret.mp4",(".mp4",))

    def test_explicit_metadata_and_exact_batch(self):
        spec=dict(videos=[dict(name=self.file.name)],date="2030-03-15",time="18:00",timezone="America/Toronto",
                  defaults=dict(made_for_kids=False,synthetic=False))
        row=p.preview(self.root,spec,now=DATE)["videos"][0]
        self.assertEqual(row["metadata"]["title"],"Vlog 1")
        spec["defaults"]["made_for_kids"]=None
        with self.assertRaises(ValueError):
            p.preview(self.root,spec,now=DATE)

    def test_resumes_after_lost_chunk_and_never_duplicates(self):
        api=FakeUpload()
        with patch.object(p,"CHUNK",4),patch.object(p,"dpapi",side_effect=lambda data,*_:data):
            first=p.upload(self.store,api,CHANNEL,self.root,self.item)
            second=p.upload(self.store,api,CHANNEL,self.root,self.item)
        self.assertEqual(first,second)
        self.assertEqual(api.begun,1)
        self.assertEqual(api.calls,[(None,0),(0,4),(None,0),(4,4),(8,2)])

    def test_expired_session_preserves_intent(self):
        api=FakeUpload(lose=True)
        with patch.object(p,"dpapi",side_effect=lambda data,*_:data):
            for _ in range(2):
                with self.assertRaisesRegex(wire.Hold,"expired"):
                    p.upload(self.store,api,CHANNEL,self.root,self.item)
        self.assertEqual(api.begun,1)

    def test_upload_created_but_session_response_lost_holds(self):
        api=FakeUpload()
        def start(*_):
            raise wire.Hold("connection lost")
        with patch.object(api,"begin",side_effect=start) as begin:
            with self.assertRaises(wire.Hold):
                p.upload(self.store,api,CHANNEL,self.root,self.item)
            with self.assertRaisesRegex(wire.Hold,"may have completed"):
                p.upload(self.store,api,CHANNEL,self.root,self.item)
        self.assertEqual(begin.call_count,1)

    def test_definite_quota_rejection_can_resume_without_duplicate(self):
        api=FakeUpload()
        with patch.object(api,"begin",side_effect=wire.Rejected(403,"quota")),self.assertRaisesRegex(wire.Hold,"quota"):
            p.upload(self.store,api,CHANNEL,self.root,self.item)
        with patch.object(p,"dpapi",side_effect=lambda data,*_:data):
            result=p.upload(self.store,api,CHANNEL,self.root,self.item)
        self.assertEqual(result["video_id"],ID)
        self.assertEqual(api.begun,1)

    def test_fixture_cannot_authorize_an_upload_or_a_schedule(self):
        from types import SimpleNamespace
        panel=SimpleNamespace(live=False,native_pilot=False,root=self.root,
                              folders=lambda:{"edited":self.root})
        for action in ("youtube-authorize-private","youtube-authorize-schedule","youtube-resume"):
            with self.assertRaises(wire.Hold):
                p.local_action(panel,action,{"phrase":"UPLOAD PRIVATE"})

    def test_write_metadata_is_explicitly_private(self):
        captured=[]
        def call(endpoint,method,data,headers):
            captured.append((endpoint,method,json.loads(data)))
            return 200,{"Location":"https://www.googleapis.com/upload/youtube/v3/videos?upload_id=fixture"},b""
        wire.YouTube(call).begin(p.metadata(self.item,"vlogsync-fixture"),10)
        endpoint,method,payload=captured[0]
        self.assertIn("notifySubscribers=false",endpoint)
        self.assertEqual(method,"POST")
        self.assertEqual(payload["status"]["privacyStatus"],"private")
        self.assertNotIn("publishAt",payload["status"])

    def test_clear_schedule_keeps_private_and_retains_mutable_status(self):
        writes=[]
        def call(endpoint,method,data,headers,timeout):
            writes.append((endpoint,method,json.loads(data)))
            return 200,{},wire.encode({"id":ID})
        api=wire.YouTube(call)
        old={"privacyStatus":"private","publishAt":"2099-02-01T23:00:00Z",
             "license":"youtube","embeddable":True,"selfDeclaredMadeForKids":False}
        api.clear_schedule(ID,old)
        self.assertEqual(writes[0][1],"PUT")
        self.assertEqual(writes[0][2]["status"],{k:v for k,v in old.items() if k!="publishAt"})
        with self.assertRaises(wire.Hold):
            api.clear_schedule(ID,{"privacyStatus":"public"})
        self.assertEqual(len(writes),1)

    def test_pinned_channel_and_session_url(self):
        with self.assertRaises(wire.Hold):
            wire.session_endpoint("https://example.org/upload/youtube/v3/videos?upload_id=x")
        reply=dict(items=[dict(id=CHANNEL["id"],snippet={"title":"fixture"},
                               contentDetails={"relatedPlaylists":{"uploads":"synthetic"}})])
        api=wire.YouTube(lambda *args:(200,{},wire.encode(reply)))
        with self.assertRaisesRegex(wire.Hold,"pinned"):
            api.channel("UC"+"y"*22)

    def test_passed_and_conflicting_schedule_never_calls_write(self):
        api=FakeUpload()
        api.metadata=dict(snippet={"tags":["fixture"],"title":"Fixture video"})
        key="a"*64
        self.store.save_intent(key,dict(video_id=ID))
        api.schedule=lambda *args:self.fail("write reached")
        own=api.videos([ID],CHANNEL["id"])[0]
        row=dict(key=key,video_id=ID,title="Fixture video",old=own["status"],marker="fixture",
                 slot="2000-01-01T00:00:00Z")
        review=dict(channel=CHANNEL["id"],timezone="America/Toronto",rows=[row])
        with self.assertRaisesRegex(wire.Hold,"has passed"):
            p.schedule_jobs(self.store,api,CHANNEL,review)
        row["slot"]="2099-01-02T00:00:00Z"
        api.inventory=lambda _:[dict(id="B1bcDEfGhI2",status=dict(publishAt="2099-01-01T19:00:00Z"))]
        with self.assertRaisesRegex(wire.Hold,"no longer free"):
            p.schedule_jobs(self.store,api,CHANNEL,review)

    def test_schedule_and_reschedule_readback(self):
        key="b"*64
        record=dict(channel=CHANNEL["id"],video_id=ID,marker="fixture")
        self.store.save_intent(key,record)
        status=dict(privacyStatus="private",uploadStatus="processed",license="youtube")
        class ScheduleApi:
            calls=0
            def videos(self,ids,c):
                return [dict(id=ID,snippet={"title":"fixture","tags":["fixture"]},status=dict(status),
                             processingDetails={"processingStatus":"succeeded"})]
            def inventory(self,c):
                return self.videos([ID],c)
            def schedule(self,id_,old,to):
                status["publishAt"]=to
                self.calls+=1
        api=ScheduleApi()
        for day in ("2099-02-01","2099-02-02"):
            plan=p.review_schedule(self.store,api,CHANNEL,dict(jobs=[key],date=day,time="18:00",timezone="America/Toronto"))
            p.schedule_jobs(self.store,api,CHANNEL,plan)
            p.schedule_jobs(self.store,api,CHANNEL,plan)
            self.assertEqual(p.load(self.store.checkpoint(key))["confirmed_slot"],plan["rows"][0]["slot"])
        self.assertEqual(api.calls,2)

if __name__=="__main__":
    unittest.main()
