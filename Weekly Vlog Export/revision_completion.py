"""Filesystem-only record for a verified revision of an already completed vlog."""
import json

def state(youtube):
    path=youtube/"VlogSync/Records/Verified output revisions.json"
    if not path.is_file():
        return {}
    doc=json.loads(path.read_bytes())
    if doc.get("schema")!=1 or not isinstance(doc.get("vlogs"),dict):
        raise RuntimeError("Unsupported verified revision record.")
    return doc["vlogs"]

def editor_held(youtube,number):
    return state(youtube).get(str(number),{}).get("editor_submission")=="held"

def prior_source(youtube,row,role,checksum,old_stamp,active_path):
    revision=state(youtube).get(str(row.get("number")))
    if not revision:
        return None
    if revision.get("date")!=row.get("recording_date") or revision.get("identity")!=row.get("ordered_identity_sha256"):
        raise RuntimeError("Revised and historical source identities disagree.")
    binding=revision["roles"][role]
    archived,active=binding["previous"],binding["active"]
    expected=f"VlogSync/Historical Archive/Vlog {row['number']} previous version/{role}/{active_path.name}"
    if (active["path"]!=active_path.as_posix() or archived["path"]!=expected or archived["sha256"]!=checksum
        or archived["stamp"][0]!=old_stamp[0] or row["path"]!=active_path.as_posix() or row["sha256"]!=checksum):
        raise RuntimeError("Revision completion paths or historical checksum are inconsistent.")
    for entry in (archived,active):
        path=youtube/entry["path"]
        stamp=path.stat()
        if [stamp.st_size,stamp.st_mtime_ns]!=entry["stamp"]:
            raise RuntimeError(f"Verified {role} revision or previous version changed.")
    return youtube/expected,archived["stamp"]
