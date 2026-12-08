"""Explicit run requests and read-only camera clearance assessment."""
import argparse
import hashlib
from filesystem_delivery import folders
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

import wve_safety as reliability
import weekly_vlog_export as weekly


def ancillary_files(volume, camera, seen):
    """List files by volume-relative path, retaining the existing DCIM preview policy."""
    def scan_error(error):
        raise error

    dcim = camera.parent
    assets = []
    for folder, _, names in os.walk(volume, onerror=scan_error):
        for name in names:
            path = Path(folder)/name
            if path.parent == camera and name in seen:
                continue
            if path.is_relative_to(dcim) and path.suffix.casefold()=='.lrv':
                continue
            assets.append(path.relative_to(volume).as_posix())
    return sorted(assets)


def preserved_ancillary(volume, dcim, assets, permanent, local):
    """Require a receipt and two matching copies, then compare with the current source."""
    preserved = set()
    for receipt in permanent.glob('*/verification.json'):
        catalog = json.loads(receipt.read_bytes())
        local_batch = local/receipt.parent.name
        for name in set(assets)-preserved:
            source = volume/name
            keys = [name]
            if source.is_relative_to(dcim):
                # Earlier receipts used paths relative to DCIM.
                keys.append(source.relative_to(dcim).as_posix())
            for key in keys:
                evidence = catalog.get(key)
                if not evidence:
                    continue
                from deployment import under
                relative = evidence.get('archive_path',key)
                paths = (source,under(receipt.parent,relative),under(local_batch,relative))
                if all(path.is_file() and path.stat().st_size==evidence['bytes']
                       and reliability.digest(path)==evidence['sha256'] for path in paths):
                    preserved.add(name)
                    break
    return sorted(preserved)


def archive_ancillary(volume, assets, permanent, local, *, today=None):
    """Reuse the two-copy clearance receipt format and verified file copier."""
    today = today or datetime.now().date().isoformat()
    inventory = {}
    for name in assets:
        source = volume/name
        weekly.exports.draft.check_path(source)
        stamp = reliability.identity(source)
        checksum = reliability.digest(source)
        if stamp!=reliability.identity(source):
            raise RuntimeError('Camera ancillary file changed during inspection')
        is_photo = source.suffix.casefold() in ('.jpg','.jpeg','.png','.heic')
        captured = weekly.camera.filename_time(source) if is_photo else None
        archive = (Path('Photos')/(captured.date().isoformat() if captured else today)/name
                   if is_photo else Path('Ancillary')/name)
        inventory[name] = dict(bytes=stamp[0],sha256=checksum,archive_path=archive.as_posix())
    if not inventory:
        return
    seal = hashlib.sha256(json.dumps(inventory,sort_keys=True).encode()).hexdigest()[:16]
    batch = f'{today} camera-{seal}'
    for root in (local,permanent):
        folder = root/batch
        for name, proof in inventory.items():
            source = volume/name
            target = folder/proof['archive_path']
            target.parent.mkdir(parents=True,exist_ok=True)
            weekly.exports.draft.check_path(target.parent)
            if target.exists():
                if target.stat().st_size!=proof['bytes'] or reliability.digest(target)!=proof['sha256']:
                    raise RuntimeError(f'Existing camera archive copy differs for {name}')
                continue
            transaction = dict(signature=reliability.identity(source),sha256=proof['sha256'],state='staging')
            reliability.publish_file(source,target,target.with_name(target.name+'.partial'),transaction,lambda:None)
        receipt = folder/'verification.json'
        if receipt.exists():
            if json.loads(receipt.read_bytes())!=inventory:
                raise RuntimeError('Existing camera archive receipt differs')
        else:
            reliability.atomic(receipt,inventory)


def assess(*, preserve=False):
    weekly.configure_production()
    root = weekly.camera_path()
    seen = {p.name:weekly.camera.sampled_id(p) for p in weekly.camera.discover_videos(root)}
    audit = weekly.camera.read_json(weekly.CAMERA_AUDIT,{'groups':[],'recordings':0})
    reviewed = weekly.camera.read_json(weekly.exports.REVIEW,{'groups':[]})['groups']
    approved = {row['date']:row['ordered_identities'] for row in audit['groups']}
    expected = {}
    issues = []
    historical_present = any(Path(c['path']).name in seen for group in reviewed for c in group['clips'])
    if historical_present and len(reviewed)!=len(approved):
        issues.append('The review and approved date counts differ.')
    for group in reviewed:
        if historical_present and [clip['identity'] for clip in group['clips']]!=approved.get(group['vlog_date']):
            issues.append('Saved order differs from verified date '+group['vlog_date'])
        for clip in group['clips']:
            name = Path(clip['path']).name
            if name in expected:
                issues.append('Duplicate saved source '+name)
            expected[name] = clip['identity']
    if historical_present and len(expected)!=audit['recordings']:
        issues.append('Approved inventory count differs.')
    records = weekly.MANAGER_ROOT/'Records'
    comparison = weekly.camera.read_json(records/'Phase 1 retained pairs content qualification - 2026-11-24.json',{}).get('groups',{})
    keep, _ = weekly.reconciled_keep()
    numbered, _ = weekly.weekly_publications()
    binding = weekly.camera.read_json(Path(weekly.os.environ['LOCALAPPDATA'])/'VlogSync'/'completion-migration-v1.json',{})
    original = weekly.camera.read_json(records/'Runs'/binding.get('run','')/'queue.json',{}).get('rounds',{})
    candidates = {}
    verified_pairs = 0
    for row in audit['groups']:
        day = row['date']
        ids = tuple(row['ordered_identities'])
        evidence = comparison.get(day,{})
        if not set(evidence.get('clips',{}))&seen.keys() and not any(
                expected.get(name) in ids for name in seen):
            continue
        clocks = evidence.get('signatures',{})
        if not all(
            (role in keep.get(ids,{}) and row['recognized'][role]['signature']==clocks.get(role))
            or (numbered.get(ids,{}).get(role,{}).get('method')=='Verified permanent numbered Google Drive publication'
                and original.get(role,{}).get(day,{}).get('signature')==clocks.get(role)
                and clocks.get(role) is not None)
            for role in weekly.exports.ROUND
        ):
            issues.append('Retained pair evidence is incomplete for '+day)
            continue
        clips = evidence.get('clips',{})
        if tuple(clips[name]['identity'] for name in clips)!=ids or not all(
                expected.get(name)==clip['identity'] and clip.get('passed') is True
                for name,clip in clips.items()):
            issues.append('Retained source comparison is incomplete for '+day)
            continue
        verified_pairs += 1
        candidates.update({name:clip['identity'] for name,clip in clips.items()})

    ledger = weekly.numbering.read(weekly.MANAGER_ROOT/'Configuration'/'numbering.json')
    assigned = {row['recording_date']:row for row in ledger['assignments']}
    destinations = folders(weekly)
    verified_days = set(approved)
    for run in sorted((records/'Runs').glob('Production-*')):
        plan = weekly.camera.read_json(run/'plan.json',{})
        queue = weekly.camera.read_json(run/'queue.json',{})
        if plan.get('mode')!='weekly' or not queue.get('publication_finished'):
            continue
        for item in plan.get('projects',[]):
            day, number, ids = item['date'],item['vlog_number'],item['identities']
            reservation = assigned.get(day,{})
            if day in verified_days or (number,weekly.numbering.fingerprint(ids))!=(
                    reservation.get('number'),reservation.get('ordered_identity_sha256')):
                continue
            proof = queue.get('content_evidence',{}).get(day,{})
            if proof.get('identities')!=ids or proof.get('samples_per_clip_per_output',0)<3:
                continue
            source_names = [Path(source['path']).name for source in item['sources']]
            if not set(source_names)&seen.keys():
                continue
            if len(source_names)!=len(ids) or len(set(source_names))!=len(ids) or set(source_names)&expected.keys():
                continue
            for role, folder in destinations.items():
                rendered = queue.get('rounds',{}).get(role,{}).get(day,{})
                delivery = queue.get('delivery',{}).get(role,{}).get(day,{})
                txn = delivery.get('transaction',{})
                path = folder/f'Vlog {number}.mp4'
                sig = rendered.get('signature')
                if (rendered.get('state')!='complete' or not sig
                    or proof.get('signatures',{}).get(role)!=sig or txn.get('signature')!=sig
                    or txn.get('state')!='verified' or Path(delivery.get('destination',''))!=path
                    or not path.is_file() or path.stat().st_size!=sig[0]
                    or not re.fullmatch(r'[0-9a-f]{64}',txn.get('sha256',''))
                    or not delivery_intact(path,txn,queue['publication_finished'])):
                    issues.append(f'Published {role.lower()} verification unavailable for Vlog {number}.')
                    break
            else:
                verified_days.add(day)
                verified_pairs += 1
                expected.update(zip(source_names,ids,strict=True))
                candidates.update(zip(source_names,ids,strict=True))

    if any(p.is_file() and p.suffix.casefold() in weekly.extra_footage.VIDEO for p in weekly.extra_footage.ROOT.rglob('*')):
        issues.append('Extra Footage must be reconciled before format clearance.')
    dcim = root.parent
    volume = dcim.parent
    other = ancillary_files(volume, root, seen)
    permanent = records/'Camera preservation'
    local = Path.home()/'Pictures'/'VlogSync Camera Preservation'
    preserved = preserved_ancillary(volume,dcim,other,permanent,local)
    if preserve:
        archive_ancillary(volume,sorted(set(other)-set(preserved)),permanent,local)
        preserved = preserved_ancillary(volume,dcim,other,permanent,local)
    uncovered = sorted(set(other)-set(preserved))
    if uncovered:
        issues.append('Camera files without verified preservation: '+', '.join(uncovered))
    pending=False
    try:
        weekly.verify_idle_renderer(allow_capcut_previews=False)
        weekly.exports.draft.require_idle(weekly.exports.ROOT)
    except RuntimeError:
        pending=True
    current = {name:value for name,value in expected.items() if name in seen}
    result = reliability.clearance(current,seen,candidates,issues=issues,native_pending=pending)
    result['content_scope']='Three sampled source windows per retained role plus the baseline timing and integrity audit.'
    result['other_camera_assets']=other
    result['uncovered_camera_assets']=uncovered
    result['other_camera_assets_preserved']=preserved
    result['disconnect_status'] = ('CapCut or another renderer is open, or a project lock remains. Close it normally before ejecting.' if pending else
                                   'CapCut is closed and the archive renderer is idle. Eject normally.')
    result.update(expected=len(current),observed=len(seen),camera=str(root),
                  assessed=datetime.now(timezone.utc).isoformat(),production_pairs=verified_pairs)
    return result


def delivery_intact(path, transaction, published):
    if 'destination_signature' in transaction:
        return reliability.identity(path)==transaction['destination_signature']
    # Legacy verified receipts have no destination stamp. Reuse the verification
    # only while the current revision predates the saved publication checkpoint.
    return path.stat().st_mtime<=published


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('pause','resume','cancel','status','camera-assessment','camera-preserve','retry-failed','troubleshooting'))
    parser.add_argument('run',nargs='?')
    parser.add_argument('--role',choices=('Master','Proxy'))
    parser.add_argument('--date')
    args = parser.parse_args()
    if args.action in ('camera-assessment','camera-preserve'):
        try:
            if args.action=='camera-preserve':
                with weekly.local_lock().open('a+b') as lock:
                    lock.seek(0)
                    weekly.msvcrt.locking(lock.fileno(),weekly.msvcrt.LK_NBLCK,1)
                    result = assess(preserve=True)
            else:
                result = assess()
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            report = reliability.diagnostic(error,None)
            result = {'safe_to_disconnect':False,'safe_to_format':False,
                      'issues':['Camera assessment could not verify saved evidence: '+report['message']]}
        print(json.dumps(result,indent=2))
        return
    if not args.run or not re.fullmatch(r'Production-[a-f0-9]{16}',args.run):
        parser.error('Supply the exact local production run ID.')
    base = weekly.RUN_ROOT/args.run
    if not (base/'plan.json').is_file():
        parser.error('The nominated local candidate run does not exist.')
    if args.action=='troubleshooting':
        record=weekly.exports.draft.read(base/'troubleshooting.json')
        print('Copy Troubleshooting Prompt for ChatGPT')
        print(json.dumps(record,indent=2))
    elif args.action=='retry-failed':
        if not args.role or not args.date:
            parser.error('Retry requires the exact role and recording date.')
        with weekly.local_lock().open('a+b') as lock:
            lock.seek(0)
            weekly.msvcrt.locking(lock.fileno(),weekly.msvcrt.LK_NBLCK,1)
            weekly.verify_idle_renderer(allow_capcut_previews=False)
            weekly.exports.draft.require_idle(weekly.exports.ROOT)
            plan=weekly.exports.draft.read(base/'plan.json')
            item=next((p for p in plan['projects'] if p['date']==args.date),None)
            if not item or not item.get('vlog_number'):
                parser.error('No reserved vlog for this date.')
            journal=base/'queue.json'
            state=weekly.exports.draft.read(journal)
            if args.date in state.get('retry_history',{}).get(args.role,{}):
                raise RuntimeError('The one retry has already been reserved.')
            reliability.safe_retry(state,args.role,args.date,Path(plan['output'])/args.role,
                                   f'Vlog {item["vlog_number"]}.mp4')
            reliability.atomic(journal,state)
            print('Retry reserved. Launch the same frozen preview to submit it.')
    elif args.action=='status':
        data = weekly.camera.read_json(base/'queue.json',{})
        print(json.dumps(dict(rounds={role:{day:r['state'] for day,r in jobs.items()}
                                     for role,jobs in data.get('rounds',{}).items()},
                              request=weekly.camera.read_json(base/'control.json',{})),indent=2))
    else:
        reliability.atomic(base/'control.json',dict(request=args.action,time=time.time()))
        print('Recorded request. A request does not establish that CapCut has stopped.')


if __name__=='__main__':
    main()
