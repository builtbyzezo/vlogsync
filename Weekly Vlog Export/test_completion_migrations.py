import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import drive_consolidation as layout
import relocated_completion as completion
from numbering import fingerprint
from publication_rebinding import migrated_pair


class CompletionMigrations(unittest.TestCase):
    def test_rebound_pair_uses_sealed_run_and_verified_ledger_assignment(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            manager = root/'VlogSync'
            config = manager/'Configuration'
            config.mkdir(parents=True)
            run = 'Production-0123456789abcdef'
            run_path = manager/'Records'/'Runs'/run
            run_path.mkdir(parents=True)
            day, identities = '2030-04-03',['source']
            recorded = dict(date=day,identities=identities,vlog_number=6)
            transaction = dict(state='verified',sha256='fixture hash',signature=[4,1])
            roles = {'Master':'Masters','Proxy':'Proxies'}
            for folder in roles.values():
                (root/folder).mkdir()
                (root/folder/'Vlog 12.mp4').write_bytes(b'clip')
            (config/'controller.json').write_text(json.dumps(dict(filesystem_exports=roles)))
            row = dict(recording_date=day,number=12,ordered_identity_sha256=fingerprint(identities))
            ledger = dict(schema=1,observed_through=0,last_assigned=dict(number=12,recording_date=day),
                          assignments=[row])
            (config/'numbering.json').write_text(json.dumps(ledger))
            plan = dict(mode='weekly',projects=[recorded])
            queue = dict(publication_finished=True,
                         delivery={role:{day:{'transaction':transaction}} for role in roles})
            hashes = []
            for name,document in (('plan',plan),('queue',queue)):
                raw = json.dumps(document).encode()
                (run_path/f'{name}.json').write_bytes(raw)
                hashes.append(hashlib.sha256(raw).hexdigest())
            proof = dict(schema=1,run=run,original_record_hashes=hashes,
                         roles={role:dict(sha256='fixture hash',stamp=[4,2]) for role in roles})
            (manager/'Records'/'Numbered publication rebinding.json').write_text(json.dumps(proof))
            number, actual_day, _, outputs = migrated_pair(manager,lambda _: [4,2])
            self.assertEqual((number,actual_day,set(outputs)),(12,day,set(roles)))
            with self.assertRaisesRegex(RuntimeError,'unavailable or changed'):
                migrated_pair(manager,lambda _: [4,3])

    def test_fresh_install_requires_no_legacy_bindings(self):
        with TemporaryDirectory() as tmp, patch.object(layout, 'STATE', Path(tmp)):
            with patch.dict('os.environ', {'LOCALAPPDATA': tmp}):
                completion.merge_completed(Path(tmp) / 'VlogSync', None, {}, {})

    def test_verified_binding_resolves_destination_and_rejects_changed_digest(self):
        with TemporaryDirectory() as tmp, patch.object(layout, 'STATE', Path(tmp)):
            root = Path(tmp)
            old = root / 'Keep' / '1080p' / 'Example.mp4'
            data = {'schema': 1, 'files': {'Keep/1080p/Example.mp4': {
                'path': '1080p Master Vlogs/Example.mp4', 'sha256': 'demo', 'stamp': [10, 20]}}}
            (root / 'drive-organization-v1.json').write_text(json.dumps(data), encoding='utf-8')
            path, stamp = layout.mounted_path(root, old, 'Master', 'demo', [10, 1])
            self.assertEqual(path, root / '1080p Master Vlogs' / 'Example.mp4')
            self.assertEqual(stamp, [10, 20])
            with self.assertRaises(RuntimeError):
                layout.mounted_path(root, old, 'Master', 'different', [10, 1])

    def test_missing_legacy_media_requires_migration_record(self):
        with TemporaryDirectory() as tmp, patch.object(layout, 'STATE', Path(tmp)):
            root = Path(tmp)
            with self.assertRaises(RuntimeError):
                layout.mounted_path(root, root / 'missing.mp4', 'Proxy', 'demo', [10, 1])


if __name__ == '__main__':
    unittest.main()
