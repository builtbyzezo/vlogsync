"""Recognize a re-numbered publication using its sealed run and current ledger."""
import hashlib
import json
from pathlib import Path
import re

from deployment import under
from numbering import fingerprint, read

ROLE_DIR = {'Master':'1080p Master Vlogs','Proxy':'720p Editor Proxies'}


def migrated_pair(manager, stamp):
    records = manager/'Records'
    proof = records/'Numbered publication rebinding.json'
    if not proof.is_file():
        proof = records/'October chronology Nov 25 binding.json'
    if not proof.is_file():
        return None
    binding = json.loads(proof.read_bytes())
    run = binding['run']
    if binding['schema']!=1 or not re.fullmatch(r'Production-[a-f0-9]{16}',run):
        raise RuntimeError('Unknown numbered publication binding')
    root = records/'Runs'/run
    original = [(root/f'{kind}.json').read_bytes() for kind in ('plan','queue')]
    if [hashlib.sha256(data).hexdigest() for data in original]!=binding['original_record_hashes']:
        raise RuntimeError('Original publication evidence changed')
    plan, queue = map(json.loads,original)
    job, = plan['projects']
    day, identities = job['date'], tuple(job['identities'])
    ledger = read(manager/'Configuration'/'numbering.json')
    row = next((r for r in ledger['assignments'] if r['recording_date']==day),None)
    if (not row or row['ordered_identity_sha256']!=fingerprint(identities)
            or not queue['publication_finished'] or plan.get('mode')!='weekly'):
        raise RuntimeError('Rebound publication does not match the verified timeline')
    config = json.loads((manager/'Configuration'/'controller.json').read_bytes())
    destinations = config.get('filesystem_exports',ROLE_DIR)
    roles = {}
    for role in ROLE_DIR:
        receipt = binding['roles'][role]
        prior = queue['delivery'][role][day]['transaction']
        target = under(manager.parent,destinations[role])/f'Vlog {row["number"]}.mp4'
        if (prior['state']!='verified' or prior['sha256']!=receipt['sha256']
                or prior['signature'][0]!=receipt['stamp'][0] or not target.is_file()
                or stamp(target)!=receipt['stamp']):
            raise RuntimeError(f'Rebound {role} is unavailable or changed for {day}')
        roles[role] = dict(path=str(target),sha256=receipt['sha256'],signature=receipt['stamp'],
                           method='Verified numbered publication binding')
    return row['number'],day,identities,roles


def merge_migrated(manager, stamp, known, versions):
    migrated = migrated_pair(manager,stamp)
    if migrated:
        _,day,identities,roles = migrated
        existing = known.setdefault(identities,{})
        for role, proof in roles.items():
            if role in existing and existing[role].get('sha256',proof['sha256'])!=proof['sha256']:
                raise RuntimeError(f'Conflicting completion evidence for {day} {role}')
            existing[role] = proof
        versions.setdefault(day,set()).update(roles)
