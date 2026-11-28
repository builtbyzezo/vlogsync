"""Replace an operator-identified soundtrack in a private CapCut working copy."""
import hashlib
import json
from pathlib import Path
import shutil
from urllib.parse import urlsplit

DEFAULT_SOURCES = {"Spotify": "https://open.spotify.com/"}
MUSIC_TYPES = {"music", "extract_music"}

def sources(value):
    if not isinstance(value,dict) or not 1<=len(value)<=8:
        raise ValueError("Supply one to eight music website shortcuts.")
    result={}
    for label,url in value.items():
        if not isinstance(label,str) or not isinstance(url,str) or not 1<=len(label.strip())<=40 or len(url)>300:
            raise ValueError("Invalid music shortcut.")
        p=urlsplit(url)
        if p.scheme!="https" or not p.hostname or p.username or p.password or any(c.isspace() for c in url):
            raise ValueError("Music shortcuts require an HTTPS website.")
        result[label.strip()]=url
    return result

def tracks(doc):
    placements={}
    for track in doc.get("tracks",[]):
        if track.get("type")=="audio":
            for segment in track.get("segments",[]):
                placements.setdefault(segment["material_id"],[]).append(segment)
    return placements

def candidates(doc):
    hits=tracks(doc)
    groups={}
    for material in doc.get("materials",{}).get("audios",[]):
        path=material.get("path")
        if material.get("type") in MUSIC_TYPES and path and material["id"] in hits:
            groups.setdefault(path,[]).append(material)
    return [{"id":ls[0]["id"],"name":ls[0].get("name") or Path(path).name,
             "placements":sum(len(hits[x["id"]]) for x in ls)}
            for path,ls in groups.items()]

def replace_audio(doc, selected, replacement, duration):
    materials=doc.get("materials",{}).get("audios",[])
    hits=tracks(doc)
    picked=[x for x in materials if x.get("id")==selected]
    if len(picked)!=1 or picked[0].get("type") not in MUSIC_TYPES or not picked[0].get("path"):
        raise ValueError("The selected soundtrack is unavailable or ambiguous.")
    old=picked[0]["path"]
    group=[x for x in materials if x.get("path")==old and x["id"] in hits]
    if not group or any(x.get("type") not in MUSIC_TYPES for x in group):
        raise ValueError("The selected file is shared with another kind of audio.")
    ids={x["id"] for x in group}
    for track in doc["tracks"]:
        for s in track.get("segments",[]):
            if s.get("material_id") in ids:
                if track["type"]!="audio" or s.get("speed",1)!=1 or s.get("reverse",False):
                    raise ValueError("This soundtrack includes an unsupported playback transform.")
                span=s.get("source_timerange") or {}
                start, length=span.get("start"),span.get("duration")
                if type(start) is not int or type(length) is not int or start<0 or length<=0:
                    raise ValueError("The soundtrack has an ambiguous source trim.")
                if start+length>duration:
                    raise ValueError(f"The MP3 is too short for the saved trims ({(start+length)/1e6:.2f}s needed).")
    for x in group:
        x.update(path=replacement,duration=duration)
    return old

def read_documents(draft):
    main=draft/"draft_content.json"
    return {p.relative_to(draft).as_posix():p.read_bytes() for p in
            [main,*sorted((draft/"Timelines").glob("*/draft_content.json"))]}

def restore_documents(draft,documents,atomic):
    for relative,data in documents.items():
        atomic(draft/relative,data)

def select_mp3():
    from tkinter import Tk, filedialog
    window=Tk()
    window.withdraw()
    window.attributes("-topmost",True)
    try:
        return filedialog.askopenfilename(parent=window,title="Choose a local MP3",
                                          filetypes=[("MP3 audio","*.mp3")])
    finally:
        window.destroy()

def apply(draft, row, action, payload, proof, probe, atomic, revision):
    import os
    import subprocess
    current=read_documents(draft)
    journal=proof/"soundtrack.json"
    history=json.loads(journal.read_bytes()) if journal.is_file() else None
    # Replay only a partially applied transaction with its exact saved documents.
    if history and history["phase"]=="pending":
        for name,data in current.items():
            if json.loads(data) not in (history["before"][name],history["after"][name]):
                raise ValueError("The draft changed during a soundtrack update. Review its saved recovery record.")
        history["phase"]="undone" if history["mode"]=="original" else "applied"
        restore_documents(draft,history["after"],atomic)
        atomic(journal,history)
    elif action=="undo":
        if not history or history["phase"]!="applied" or revision(draft)!=history["revision"]:
            raise ValueError("Undo is available only while the replacement revision is unchanged.")
        history=dict(phase="pending",before=history["after"],after=history["before"],
                     prior_audio=history["prior_audio"],approved_audio=history["prior_audio"],mode="original")
        atomic(journal,history)
        restore_documents(draft,history["after"],atomic)
        history["phase"]="undone"
    else:
        if history and history["phase"]=="applied":
            raise ValueError("Restore original music before choosing another replacement.")
        if payload.get("revision")!=row["revision"] or revision(draft)!=row["revision"]:
            raise ValueError("Review the current edit before replacing music.")
        path=Path(payload["path"])
        if (not path.is_absolute() or path.anchor.startswith(("\\\\","//")) or path.suffix.lower()!=".mp3"
                or not path.is_file() or path.resolve()!=path.absolute() or not 0<path.stat().st_size<=128*1024**2):
            raise ValueError("Choose an existing local MP3 of up to 128 MiB.")
        selected=payload["material"]
        evidence=json.loads(subprocess.run([str(probe),"-v","error","-show_streams","-show_format","-of","json",str(path)],
                                           check=True,capture_output=True,timeout=20).stdout)
        stream,=evidence["streams"]
        if stream.get("codec_name")!="mp3" or stream.get("codec_type")!="audio":
            raise ValueError("The selected file is not a supported single-stream MP3.")
        from fractions import Fraction
        duration=int(Fraction(stream["duration"])*1000000)
        # MP3 padding can shorten audible content by up to an encoder frame at each end.
        usable=duration-100000
        with path.open("rb") as source:
            sha=hashlib.file_digest(source,"sha256").hexdigest()
        asset=proof/(sha+".mp3")
        if not asset.exists():
            with path.open("rb") as source,asset.open("xb") as output:
                shutil.copyfileobj(source,output)
        with asset.open("rb") as check:
            if hashlib.file_digest(check,"sha256").hexdigest()!=sha:
                raise ValueError("Replacement audio changed during staging.")
        name=asset.as_posix()
        before={p:json.loads(data) for p,data in current.items()}
        after={p:json.loads(data) for p,data in current.items()}
        old=None
        for p,data in after.items():
            previous=replace_audio(data,selected,name,usable)
            if old is not None and old!=previous:
                raise ValueError("CapCut timeline mirrors disagree on the soundtrack.")
            old=previous
        if any(old.replace("/","\\").encode() in f.read_bytes() or old.encode() in f.read_bytes()
               for f in draft.glob("subdraft/*/draft_content.json")):
            raise ValueError("The selected soundtrack is also used in a nested timeline.")
        prior=row.get("approved_external_audio",{})
        history=dict(phase="pending",mode="replacement",before=before,after=after,
                     prior_audio=prior,approved_audio=prior|{name:sha},label=path.name)
        atomic(journal,history)
        restore_documents(draft,after,atomic)
        history["phase"]="undone" if history["mode"]=="original" else "applied"
    history["revision"]=revision(draft)
    atomic(journal,history)
    row.update(state="review",revision=history["revision"],approved_external_audio=history["approved_audio"],
               soundtrack_label=history.get("label") if history["mode"]=="replacement" else None)
