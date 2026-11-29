"""Private-first uploads and explicitly approved YouTube scheduling."""
import argparse
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from youtube_api import (API, READ, SCHEDULE, UPLOAD_GRANT, RETRY, VIDEO_ID, CHANNEL_ID,
                          Authorized, Hold, Rejected, YouTube, checked, client_file, consent, dpapi, encode)

UTC = dt.timezone.utc
LEAD = dt.timedelta(minutes=30)
CHUNK = 8 * 1024**2
MAX = 20
MEDIA_MAX = 256 * 1024**3
IMAGE_MAX = 50_000_000
LOCAL = Path(os.environ["LOCALAPPDATA"]) / "VlogSync" / "YouTube"
DEFAULTS = dict(title="{name}", description="", tags=[], category="22",
                made_for_kids=None, synthetic=None, license="youtube", embeddable=True, public_stats=True)

def stamp(path):
    info = path.stat()
    return [info.st_size, info.st_mtime_ns]

def sha(path):
    before = stamp(path)
    with path.open("rb") as source:
        result = hashlib.file_digest(source, "sha256").hexdigest()
    if stamp(path) != before:
        raise Hold("A source changed while its checksum was read.")
    return result

def load(path, default=None):
    return json.loads(path.read_bytes()) if path.is_file() else default

def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".new")
    with temp.open("wb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)

def write(path, doc):
    save(path, encode(doc))

def sealed(doc):
    return hashlib.sha256(encode(doc)).hexdigest()

@contextmanager
def lease(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Hold("A YouTube worker or another review operation is active.") from None
        yield

def owned_file(folder, name, extensions):
    if not isinstance(name, str) or Path(name).name != name or ":" in name:
        raise ValueError("Select a file directly inside Edited Videos.")
    path = folder / name
    if (path.suffix.casefold() not in extensions or not path.is_file()
        or path.resolve() != folder.resolve()/name or path.is_symlink()):
        raise ValueError("The selected file is unavailable or outside Edited Videos.")
    return path

def stem(path):
    value = re.sub(r"(?i)[ _-]+(?:thumbnail|thumb)$", "", path.stem)
    return re.sub(r"[ _-]+", " ", value.strip().casefold())

def discover(folder):
    if not folder.is_dir():
        raise Hold("Edited Videos is unavailable.")
    names = sorted(folder.iterdir(), key=lambda p: [int(s) if s.isdigit() else s.casefold() for s in re.split(r"(\d+)", p.name)])
    images = {}
    videos = []
    for path in names:
        if not path.is_file() or path.is_symlink() or path.resolve()!=folder.resolve()/path.name:
            continue
        suffix = path.suffix.casefold()
        if suffix in (".jpg", ".jpeg", ".png") and 0 < path.stat().st_size <= IMAGE_MAX:
            images.setdefault(stem(path), []).append(path.name)
        elif suffix == ".mp4" and 0 < path.stat().st_size <= MEDIA_MAX and not path.name.startswith("."):
            videos.append(path)
    counts = {}
    for path in videos:
        counts[stem(path)] = counts.get(stem(path), 0) + 1
    return [{"name": p.name, "bytes": p.stat().st_size,
             "thumbnails": images.get(stem(p), []),
             "thumbnail": images[stem(p)][0] if counts[stem(p)] == 1 and len(images.get(stem(p), [])) == 1 else None}
             for p in videos]

def validate_metadata(value):
    text = (("title",100),("description",5000))
    for key, limit in text:
        s = value.get(key)
        if (not isinstance(s,str) or len(s.encode()) > limit or (key=="title" and not s.strip()) or "<" in s or ">" in s
                or any(ord(c)<32 and (key!="description" or c not in "\r\n\t") for c in s)):
            raise ValueError(f"Invalid YouTube {key}.")
    tags = value.get("tags")
    if (not isinstance(tags,list) or any(not isinstance(t,str) or not t.strip() or any(c in t for c in "<>\r\n") for t in tags)
            or sum(len(t)+(2 if " " in t else 0)+1 for t in tags)>420
            or any(t.casefold().startswith("vlogsync-") for t in tags)):
        raise ValueError("Use up to 420 characters of tags; VlogSync reserves room for its recovery tag.")
    if not isinstance(value.get("category"),str) or not re.fullmatch(r"[1-9]\d?",value["category"]):
        raise ValueError("Enter a valid YouTube category ID.")
    if value.get("license") not in ("youtube","creativeCommon") or any(type(value.get(k)) is not bool for k in
            ("made_for_kids","synthetic","embeddable","public_stats")):
        raise ValueError("Confirm audience, altered-content disclosure and other publishing settings.")
    return {k:value[k] for k in DEFAULTS}

def zone(value):
    try:
        return ZoneInfo(value)
    except (TypeError, ZoneInfoNotFoundError):
        raise ValueError("Enter a valid IANA time zone such as America/Toronto.") from None

def at_local(day, hour, tz):
    wall = dt.datetime.combine(day, hour)
    candidates = {wall.replace(tzinfo=tz, fold=f).astimezone(UTC) for f in (0,1)
                  if wall.replace(tzinfo=tz, fold=f).astimezone(UTC).astimezone(tz).replace(tzinfo=None)==wall}
    if len(candidates)!=1:
        raise ValueError(f"{day} {hour:%H:%M} is skipped or ambiguous in {tz.key}. Choose another time.")
    return candidates.pop()

def from_iso(s):
    parsed = dt.datetime.fromisoformat(s)
    if parsed.tzinfo is None:
        raise ValueError("A YouTube timestamp has no time zone.")
    return parsed.astimezone(UTC)

def iso(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00","Z")

def future(value, now):
    if value < now + LEAD:
        raise Hold("The proposed time is within 30 minutes or has passed. Replan; the video stays private.")

def daily(first, hour, tz, count, inventory=(), now=None, exclude=()):
    now = now or dt.datetime.now(UTC)
    start = dt.date.fromisoformat(first)
    clock = dt.time.fromisoformat(hour)
    if clock.tzinfo or clock.second or clock.microsecond:
        raise ValueError("Use a daily time in HH:MM.")
    tz = zone(tz)
    busy = {from_iso(row["status"]["publishAt"]).astimezone(tz).date()
            for row in inventory if row["id"] not in exclude and row.get("status",{}).get("publishAt")}
    slots = []
    for n in range(366):
        if len(slots)==count:
            return slots
        day = start + dt.timedelta(days=n)
        if day in busy:
            continue
        target = at_local(day,clock,tz)
        future(target,now)
        slots.append(iso(target))
    raise Hold("There are no available daily slots in the next year.")

def preview(folder, request, inventory=(), protect=(), now=None):
    selected = request.get("videos")
    if not isinstance(selected,list) or not 1 <= len(selected) <= MAX or len({r["name"] for r in selected}) != len(selected):
        raise ValueError("Select one to twenty distinct finished videos.")
    defaults = DEFAULTS | request.get("defaults",{})
    time_zone = request["timezone"]
    slots = daily(request["date"],request["time"],time_zone,len(selected),inventory,now)
    result = []
    names = {x["name"]:x for x in discover(folder)}
    for selection, slot in zip(selected,slots,strict=True):
        video = owned_file(folder,selection["name"],(".mp4",))
        if video.name not in names or video.name.casefold() in protect:
            raise Hold("This video is ineligible or held pending a privacy review.")
        details = defaults | selection.get("metadata",{})
        details["title"] = details["title"].replace("{name}",video.stem)
        metadata = validate_metadata(details)
        image = selection.get("thumbnail",names[video.name]["thumbnail"])
        thumbnail = owned_file(folder,image,(".png",".jpg",".jpeg")) if image else None
        result.append(dict(name=video.name, stamp=stamp(video), metadata=metadata,publish_at=slot,
                           thumbnail=thumbnail.name if thumbnail else None,
                           thumbnail_sha=sha(thumbnail) if thumbnail else None))
    return dict(timezone=time_zone, videos=result, mode="private first", scope="one private upload per exact file",
                schedule_verified=bool(request.get("inventory_checked",False)))

class Store:
    def __init__(self, root=LOCAL):
        self.root = root
        self.lock = root/"worker.lock"
        self.grant_path = root/"desktop-grant.bin"
        self.pin = root/"channel.json"
        self.queue = root/"queue.json"
        self.progress = root/"progress.json"
        self.approvals = root/"approvals"
        self.intents = root/"intents"
        self.defaults = root/"defaults.json"

    def grant(self):
        if not self.grant_path.is_file():
            raise Hold("Connect an authorized YouTube Desktop account first.")
        return json.loads(dpapi(self.grant_path.read_bytes(),True))

    def api(self, required):
        grant = self.grant()
        if not set(required) <= set(grant["scopes"]):
            raise Hold("This action needs separate YouTube authorization.")
        expected = self.pinned()
        return YouTube(Authorized(grant).call),expected

    def pinned(self):
        pinned = load(self.pin,{})
        if not CHANNEL_ID.fullmatch(pinned.get("id","")):
            raise Hold("Confirm an exact YouTube channel ID before sending media.")
        return pinned["id"]

    def connect(self, path, expected, scope, reset=False):
        if not CHANNEL_ID.fullmatch(expected):
            raise ValueError("Provide the exact YouTube channel ID (UC…).")
        current = load(self.pin,{})
        if current and current["id"]!=expected:
            raise Hold("This local queue is pinned to a different channel.")
        client = client_file(path)
        scopes = UPLOAD_GRANT | ({SCHEDULE} if scope=="schedule" else set())
        if self.grant_path.is_file() and not reset:
            current_grant = self.grant()
            if current_grant["client"]["client_id"]==client["client_id"] and scopes <= set(current_grant["scopes"]):
                c = YouTube(Authorized(current_grant).call).channel(expected)
                write(self.pin,{"id":c["id"],"title":c["title"]})
                return c
        token = consent(client,scopes)
        grant = dict(client=client,refresh_token=token["refresh_token"],scopes=sorted(scopes))
        c = YouTube(Authorized(grant,token).call).channel(expected)
        save(self.grant_path,dpapi(encode(grant)))
        write(self.pin,{"id":c["id"],"title":c["title"]})
        return c

    def checkpoint(self, key):
        return self.intents/(key+".json")

    def save_intent(self, key, row):
        write(self.checkpoint(key),row)

def media_check(path, expected, binary):
    if stamp(path)!=expected:
        raise Hold("A source no longer matches the review.")
    try:
        raw = subprocess.run([str(binary),"-v","error","-show_format","-show_streams","-of","json",str(path)],
                             capture_output=True,check=True,timeout=30).stdout
        media = json.loads(raw)
        duration = float(media["format"]["duration"])
        if not 0<duration<=12*3600 or not any(r["codec_type"]=="video" for r in media["streams"]):
            raise ValueError()
    except (subprocess.SubprocessError,OSError,KeyError,ValueError) as error:
        raise Hold("The selected MP4 could not be verified as a video of up to 12 hours.") from None
    return sha(path)

def accepted_offset(headers, size):
    value = headers.get("Range")
    if not value:
        return 0
    match = re.fullmatch(r"bytes=0-(\d+)", value)
    if not match or int(match[1]) >= size:
        raise Hold("YouTube returned an invalid upload range.")
    return int(match[1])+1

def metadata(item, marker):
    x = item["metadata"]
    return dict(snippet=dict(title=x["title"],description=x["description"],tags=[*x["tags"],marker],
                             categoryId=x["category"]),
                status=dict(privacyStatus="private",selfDeclaredMadeForKids=x["made_for_kids"],
                            containsSyntheticMedia=x["synthetic"],license=x["license"],
                            embeddable=x["embeddable"],publicStatsViewable=x["public_stats"]))

def tagged_inventory(api, channel, marker):
    return [x for x in api.inventory(channel) if marker in x["snippet"].get("tags",[])]

def assert_private(video):
    status=video["status"]
    if status.get("privacyStatus")!="private" or status.get("publishAt"):
        raise Hold("The existing video is no longer unscheduled and private. Review it in YouTube Studio.")

def upload(store, api, channel, folder, item):
    path = owned_file(folder,item["name"],(".mp4",))
    if stamp(path)!=item["stamp"] or sha(path)!=item["sha256"]:
        raise Hold("The reviewed video bytes changed. Create a fresh review.")
    key = sealed([channel["id"],item["sha256"]])
    marker = "vlogsync-"+key[:32]
    cp = store.checkpoint(key)
    record = load(cp)
    existing_id = record.get("video_id") if record else None
    session_file = store.intents/(key+".session")
    if record and record["approved_metadata"]!=item["metadata"]:
        raise Hold("This exact video already has an upload record with different metadata. Inspect its video ID.")
    if not existing_id and (not record or not session_file.is_file()):
        matches = tagged_inventory(api,channel,marker)
        if len(matches)>1:
            raise Hold("More than one upload has the same recovery tag. Reconcile it in Studio.")
        if matches:
            assert_private(matches[0])
            existing_id = matches[0]["id"]
        elif record and record["state"]!="start-rejected":
            raise Hold("A prior upload may have completed. Review the channel before attempting another upload.")
        elif any(v["snippet"]["title"].strip().casefold()==item["metadata"]["title"].strip().casefold()
                 for v in api.inventory(channel)):
            raise Hold("A video on this channel already uses that title. Reconcile it in Studio before uploading.")
    if not record or record["state"]=="start-rejected":
        record = dict(channel=channel["id"],sha256=item["sha256"],filename=item["name"],
                      marker=marker,approved_metadata=item["metadata"],state="upload-intent")
        store.save_intent(key,record)
        if not existing_id:
            try:
                session=api.begin(metadata(item,marker),item["stamp"][0])
            except Rejected as error:
                if error.status in (400,401,403,429):
                    record["state"]="start-rejected"
                    store.save_intent(key,record)
                raise
            save(session_file,dpapi(session.encode()))
    if not existing_id:
        if not session_file.is_file():
            raise Hold("The resumable session is unavailable. Review the upload in Studio.")
        session=dpapi(session_file.read_bytes(),True).decode()
        size=item["stamp"][0]
        attempt=0
        def next_reply():
            try:
                return api.upload_chunk(session,size)
            except Hold:
                return 503,{},b""
        response=next_reply()
        with path.open("rb") as file:
            while True:
                code,headers,_=response
                if code in (200,201):
                    video=checked(response)
                    existing_id=video.get("id")
                    if not VIDEO_ID.fullmatch(existing_id or ""):
                        raise Hold("YouTube completion did not return a valid video ID. Review Studio.")
                    break
                if code in (404,410):
                    matches=tagged_inventory(api,channel,marker)
                    if len(matches)!=1:
                        raise Hold("The upload session expired and the final ID could not be proved. No new upload was started.")
                    assert_private(matches[0])
                    existing_id=matches[0]["id"]
                    break
                if code in RETRY:
                    attempt+=1
                    if attempt>5:
                        raise Hold("YouTube retries reached their limit. Resume the saved upload later.")
                    delay=headers.get("Retry-After","")
                    time.sleep(max(min(2**attempt,32),min(int(delay),120) if delay.isdigit() else 0))
                    response=next_reply()
                    continue
                if code!=308:
                    checked(response)
                offset=accepted_offset(headers,size)
                if offset > record.get("accepted_bytes",0):
                    attempt=0
                elif record.get("accepted_bytes") == offset:
                    attempt+=1
                    if attempt>5:
                        raise Hold("YouTube did not acknowledge further bytes. Resume the existing session later.")
                record["accepted_bytes"]=offset
                store.save_intent(key,record)
                write(store.progress,dict(state="uploading",filename=item["name"],accepted_bytes=offset,total=size))
                if stamp(path)!=item["stamp"]:
                    raise Hold("The selected MP4 changed during upload; the partial session is preserved.")
                file.seek(offset)
                data=file.read(min(CHUNK,size-offset))
                if not data:
                    raise Hold("A source read stopped before the expected length.")
                try:
                    response=api.upload_chunk(session,size,data,offset)
                except Hold:
                    response=next_reply()
    if not VIDEO_ID.fullmatch(existing_id or ""):
        raise Hold("The recovered YouTube ID is invalid.")
    record.update(video_id=existing_id,state="uploaded")
    store.save_intent(key,record)
    info,=api.videos([existing_id],channel["id"])
    assert_private(info)
    if marker not in info["snippet"].get("tags",[]) or stamp(path)!=item["stamp"]:
        raise Hold("The confirmed video does not match the reviewed upload.")
    record["processing"]=info.get("processingDetails",{}).get("processingStatus","unknown")
    if info["status"].get("uploadStatus") in ("failed","rejected","deleted") or record["processing"] in ("failed","terminated"):
        store.save_intent(key,record)
        raise Hold("YouTube reported a processing failure or rejection. This ID is retained; no duplicate will be uploaded.")
    if item["thumbnail"] and record["processing"]=="succeeded" and record.get("thumbnail_sha")!=item["thumbnail_sha"]:
        image=owned_file(folder,item["thumbnail"],(".png",".jpg",".jpeg"))
        with image.open("rb") as stream:
            data=stream.read(IMAGE_MAX+1)
        if len(data)>IMAGE_MAX or hashlib.sha256(data).hexdigest()!=item["thumbnail_sha"]:
            raise Hold("The approved thumbnail changed or exceeds the YouTube limit.")
        mime="image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg" if data.startswith(b"\xff\xd8\xff") else None
        if not mime:
            raise Hold("The thumbnail is not a supported PNG or JPEG.")
        if not api.thumbnail(existing_id,data,mime).get("items"):
            raise Hold("YouTube did not report an applied thumbnail.")
        record["thumbnail_sha"]=item["thumbnail_sha"]
    record["requested_thumbnail_sha"]=item["thumbnail_sha"]
    record["suggested_slot"]=item["publish_at"]
    store.save_intent(key,record)
    return dict(key=key,video_id=existing_id,processing=record["processing"],visibility="private",
                thumbnail_pending=bool(item["thumbnail_sha"] and record.get("thumbnail_sha")!=item["thumbnail_sha"]))

def review_schedule(store, api, channel, spec):
    jobs=spec.get("jobs")
    if not isinstance(jobs,list) or not 1<=len(jobs)<=MAX or len(set(jobs))!=len(jobs):
        raise ValueError("Select one to twenty uploaded videos.")
    records=[]
    for key in jobs:
        if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{64}",key):
            raise ValueError("Invalid upload reference.")
        record=load(store.checkpoint(key),{})
        if record.get("channel")!=channel["id"] or not VIDEO_ID.fullmatch(record.get("video_id","")):
            raise Hold("Channel or uploaded video ID not verified.")
        records.append((key,record))
    before={x["id"]:x for x in api.videos([r["video_id"] for _,r in records],channel["id"])}
    slots=daily(spec["date"],spec["time"],spec["timezone"],len(records),api.inventory(channel),
                exclude=[r["video_id"] for _,r in records])
    reviewed=[]
    for (key,row),at in zip(records,slots,strict=True):
        v=before[row["video_id"]]
        status=v["status"]
        if (status.get("privacyStatus")!="private" or v.get("processingDetails",{}).get("processingStatus")!="succeeded"
            or status.get("uploadStatus")!="processed" or row["marker"] not in v["snippet"].get("tags",[])
            or status.get("publishAt") and (not row.get("confirmed_slot") or
                from_iso(status["publishAt"])!=from_iso(row["confirmed_slot"]))
            or row.get("confirmed_slot") and not status.get("publishAt")
            or row.get("requested_thumbnail_sha")!=row.get("thumbnail_sha")):
            raise Hold("Only processed private uploads created here, with confirmed thumbnails and unchanged schedules, can be scheduled.")
        reviewed.append(dict(key=key,video_id=row["video_id"],title=v["snippet"]["title"],old=status,
                             slot=at,marker=row["marker"]))
    return dict(channel=channel["id"],timezone=spec["timezone"],rows=reviewed,mode="public schedule")

def schedule_jobs(store, api, channel, review):
    if review["channel"]!=channel["id"]:
        raise Hold("The reviewed scheduling channel changed.")
    for job in review["rows"]:
        record=load(store.checkpoint(job["key"]),{})
        target=from_iso(job["slot"])
        own,=api.videos([job["video_id"]],channel["id"])
        current=own["status"]
        if (current.get("privacyStatus")!="private" or own.get("processingDetails",{}).get("processingStatus")!="succeeded"
            or job["marker"] not in own["snippet"].get("tags",[]) or record.get("video_id")!=job["video_id"]
            or own["snippet"]["title"]!=job["title"]):
            raise Hold("The reviewed video, privacy, title or processing state changed.")
        if record.get("schedule_intent")==job["slot"] and current.get("publishAt") and from_iso(current["publishAt"])==target:
            record.update(confirmed_slot=job["slot"],state="scheduled")
            store.save_intent(job["key"],record)
            continue
        if current!=job["old"]:
            raise Hold("The existing YouTube schedule or other status changed. Review it again.")
        # Do not let a nearly due existing schedule go public while changing it.
        if current.get("publishAt"):
            future(from_iso(current["publishAt"]),dt.datetime.now(UTC))
        tz=zone(review["timezone"])
        busy=[v for v in api.inventory(channel) if v["id"]!=job["video_id"] and v["status"].get("publishAt")
              and from_iso(v["status"]["publishAt"]).astimezone(tz).date()==target.astimezone(tz).date()]
        if busy:
            raise Hold("A reviewed date is no longer free. No different time was substituted.")
        record["schedule_intent"]=job["slot"]
        store.save_intent(job["key"],record)
        future(target,dt.datetime.now(UTC))
        api.schedule(job["video_id"],current,job["slot"])
        verified,=api.videos([job["video_id"]],channel["id"])
        actual=verified["status"]
        if actual.get("privacyStatus")!="private" or not actual.get("publishAt") or from_iso(actual["publishAt"])!=target:
            raise Hold("YouTube did not independently confirm the exact scheduled timestamp.")
        record.update(confirmed_slot=job["slot"],state="scheduled")
        store.save_intent(job["key"],record)

def run(store, pinned_approval=None):
    with lease(store.lock):
        queue=load(store.queue,{})
        plan=load(store.approvals/(queue.get("approval","")+".json"),{})
        if not plan or sealed(plan)!=queue["approval"] or (pinned_approval and pinned_approval!=queue["approval"]):
            raise Hold("No valid sealed YouTube review is queued.")
        scheduling=plan["mode"]=="public schedule"
        api,expected=store.api({SCHEDULE,READ} if scheduling else UPLOAD_GRANT)
        channel=api.channel(expected)
        if plan["channel"]!=channel["id"]:
            raise Hold("The authorized channel differs from the batch review.")
        if scheduling:
            schedule_jobs(store,api,channel,plan)
            result=[]
        else:
            root=Path(plan["folder"])
            result=[upload(store,api,channel,root,item) for item in plan["videos"]]
        write(store.progress,dict(state="complete",phase=plan["mode"],results=result))

def start_worker(store, plan):
    with lease(store.lock):
        pin=store.pinned()
        if plan["channel"]!=pin:
            raise Hold("The approved channel changed.")
        current=load(store.progress,{})
        if current.get("state")=="starting" and time.time()-current.get("started",0)<60:
            raise Hold("A YouTube worker is already starting.")
        key=sealed(plan)
        write(store.approvals/(key+".json"),plan)
        write(store.queue,dict(approval=key))
        write(store.progress,dict(state="starting",phase=plan["mode"],started=time.time()))
    process=subprocess.Popen([sys.executable,"-B",str(Path(__file__).resolve()),"--root",str(store.root),"worker","--approval",key],
                            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    return {"worker_pid":process.pid}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=LOCAL)
    sub=parser.add_subparsers(dest="command",required=True)
    command=sub.add_parser("connect")
    command.add_argument("desktop_client",type=Path)
    command.add_argument("channel")
    command.add_argument("--scheduling",action="store_true")
    command.add_argument("--reauthorize",action="store_true")
    worker=sub.add_parser("worker")
    worker.add_argument("--approval")
    sub.add_parser("status")
    review=sub.add_parser("review-private")
    review.add_argument("edited_folder",type=Path)
    review.add_argument("batch",type=Path)
    review.add_argument("ffprobe",type=Path)
    approve=sub.add_parser("approve-private")
    approve.add_argument("key")
    approve.add_argument("phrase")
    args=parser.parse_args()
    private=LOCAL.parent.resolve()
    if not args.root.resolve().is_relative_to(private):
        parser.error("Keep YouTube credentials and checkpoints under the local VlogSync application data directory.")
    store=Store(args.root)
    if args.command=="connect":
        with lease(store.lock):
            channel=store.connect(args.desktop_client,args.channel,"schedule" if args.scheduling else "private",args.reauthorize)
        print(f"Connected channel {channel['title']} ({channel['id']}). No media sent.")
    elif args.command=="review-private":
        if args.edited_folder.name.casefold()!="edited videos":
            raise Hold("The selected folder must be Edited Videos.")
        with lease(store.lock):
            plan=ready_batch(store,args.edited_folder,load(args.batch),args.ffprobe)
            key=sealed(plan)
            write(store.root/"reviews"/(key+".json"),plan)
        print(json.dumps(dict(key=key,review=plan),indent=2))
    elif args.command=="approve-private":
        plan=authorized_review(store,args.key)
        if args.phrase!="UPLOAD PRIVATE" or plan["mode"]!="private first" or not plan["schedule_verified"]:
            raise Hold("Confirm the pinned channel, exact review key and private upload approval.")
        print(json.dumps(start_worker(store,plan)))
    elif args.command=="status":
        print(json.dumps(load(store.progress,{"state":"idle"}),indent=2))
    else:
        try:
            run(store,args.approval)
        except Hold as error:
            write(store.progress,dict(state="held",message=str(error)))
            sys.exit(1)
        except (OSError,ValueError,KeyError,TypeError):
            write(store.progress,dict(state="held",message="The local checkpoint or YouTube response could not be verified. Inspect saved records."))
            sys.exit(1)


def protected_names(folder):
    file=folder.parent/"VlogSync/Records/Verified output revisions.json"
    doc=load(file,{})
    held={int(n) for n,r in doc.get("vlogs",{}).items() if r.get("editor_submission")=="held"}
    return {p.name.casefold() for p in folder.iterdir() if
            (m:=re.match(r"(?i)^vlog[ -]+(\d+)(?=\D|$)",p.stem)) and int(m[1]) in held}

def ready_batch(store, folder, request, binary, search=True):
    channel=None
    existing=[]
    if search and store.grant_path.is_file():
        api,identity=store.api(UPLOAD_GRANT)
        channel=api.channel(identity)
        existing=api.inventory(channel)
    plan=preview(folder,request|{"inventory_checked":channel is not None},existing,protected_names(folder))
    plan["channel"]=channel["id"] if channel else None
    plan["folder"]=str(folder.resolve())
    for item in plan["videos"]:
        item["sha256"]=media_check(folder/item["name"],item["stamp"],binary)
    return plan

def authorized_review(store, token):
    if not isinstance(token,str) or not re.fullmatch(r"[a-f0-9]{64}",token):
        raise ValueError("The batch review is missing.")
    plan=load(store.root/"reviews"/(token+".json"),{})
    if not plan or sealed(plan)!=token:
        raise Hold("Review the batch again before authorizing.")
    return plan

def resume_approved(store):
    queue=load(store.queue,{})
    key=queue.get("approval")
    if not isinstance(key,str) or not re.fullmatch(r"[a-f0-9]{64}",key):
        raise Hold("No approved upload batch to resume.")
    plan=load(store.approvals/(key+".json"),{})
    if not plan or sealed(plan)!=key:
        raise Hold("The approved upload plan changed.")
    return start_worker(store,plan)

def local_action(panel, action, data):
    folder=panel.folders()["edited"]
    store=Store() if panel.live and not panel.native_pilot else Store(LOCAL/"Fixtures"/sealed(str(panel.root)))
    live=panel.live and not panel.native_pilot
    if action=="youtube-resume":
        if not live:
            raise Hold("Fixture panels cannot send videos.")
        return resume_approved(store)
    if action=="youtube-list":
        jobs=[r|{"key":p.stem} for p in store.intents.glob("*.json") if
              (r:=load(p,{})).get("video_id")]
        available=[row for row in discover(folder) if row["name"].casefold() not in protected_names(folder)]
        images=sorted(p.name for p in folder.iterdir() if p.is_file() and not p.is_symlink()
                      and p.suffix.casefold() in (".png",".jpg",".jpeg") and 0<p.stat().st_size<=IMAGE_MAX)
        return dict(files=available,jobs=jobs,images=images,live=live,channel=load(store.pin),
                    progress=load(store.progress,{"state":"idle"}),can_resume=store.queue.is_file(),defaults=load(store.defaults,DEFAULTS))
    if action=="youtube-save-defaults":
        values=data["defaults"]
        write(store.defaults,validate_metadata(DEFAULTS|values))
        return {"saved":True}
    if action in ("youtube-preview","youtube-schedule-preview"):
        with lease(store.lock):
            if action=="youtube-preview":
                from weekly_vlog_export import exports
                plan=ready_batch(store,folder,data,exports.PROBE,search=live)
            else:
                if not live:
                    raise Hold("Public scheduling is unavailable in this fixture.")
                api,expected=store.api({READ})
                plan=review_schedule(store,api,api.channel(expected),data)
            key=sealed(plan)
            write(store.root/"reviews"/(key+".json"),plan)
        return dict(review=plan,key=key)
    if action in ("youtube-authorize-private","youtube-authorize-schedule"):
        if not live:
            raise Hold("This candidate panel cannot send private or public uploads.")
        plan=authorized_review(store,data.get("key"))
        if action=="youtube-authorize-private":
            if data.get("phrase")!="UPLOAD PRIVATE" or plan["mode"]!="private first" or not plan["schedule_verified"]:
                raise Hold("A connected channel, verified inventory and explicit private upload approval are required.")
        elif (data.get("phrase")!="SCHEDULE PUBLIC" or data.get("studio_reviewed") is not True
              or plan["mode"]!="public schedule"):
            raise Hold("Confirm YouTube Studio checks and authorize these exact public dates.")
        return start_worker(store,plan)
    raise ValueError("Unknown YouTube action.")

if __name__=="__main__":
    main()
