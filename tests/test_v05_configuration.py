import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from filecat.__main__ import edit_tag
from filecat.catalog import connect
from filecat.configuration import export_snapshot, export_to, import_snapshot, initialize_configuration, preview_import
from filecat.desktop import router
from filecat.locations import read_config
from filecat.runner import run_command


class ConfigurationTests(unittest.TestCase):
    def test_sqlite_ownership_and_configuration_import_round_trip(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            seed_path = folder/'seed.json'
            db_path = folder/'catalog.sqlite3'
            first = folder/'first'
            first.mkdir()
            sample = first/'test.txt'
            sample.write_text('sample', encoding='utf-8')
            seed = {'folder_groups':[{'name':'Main','paths':[{'path':'first'}]}],
                    'tags':{'sample':['alias']},
                    'llm': {'default':'local', 'profiles':{'local':{'backend':'ollama','model':'original'}}},
                    'classifiers':[dict(name='tags',method='rule',version=1,file_types=['txt'],
                                        initial_tagger=True,prompt_or_handler='["sample"]',
                                        output_schema={'type':'array'})]}
            seed_path.write_text(json.dumps(seed), encoding='utf-8')
            with closing(connect(db_path)) as db:
                initialize_configuration(db, seed_path, read_config(seed_path))
                self.assertEqual(run_command(db, {}, folder, 'classify', {})['outputs_saved'], 1)
                edit_tag(db, 'add', sample, 'manual')
                extra = folder/'added-in-setup'
                extra.mkdir()
                (extra/'second.txt').write_text('another', encoding='utf-8')
                with db:
                    group_id = db.execute('SELECT group_id FROM folder_group').fetchone()[0]
                    db.execute('INSERT INTO folder_group_path VALUES (?, ?, 1)', (group_id, extra.as_posix().lower()+'/'))
                    db.execute('UPDATE llm_provider SET profile_json=? WHERE name=?',
                               ('{"backend":"ollama","model":"from-sqlite"}','local'))
                live = export_snapshot(db)

            changed = dict(seed, folder_groups=[{'name':'Incoming','paths':[{'path':'first'}]}])
            seed_path.write_text(json.dumps(changed), encoding='utf-8')
            with closing(connect(db_path)) as db:
                initialize_configuration(db, seed_path, read_config(seed_path))
                self.assertEqual(export_snapshot(db), live)
                self.assertEqual(router(db, changed)({'method':'llm', 'file_type':'txt', 'path':str(sample)})[1].model,
                                 'from-sqlite')
                self.assertEqual(run_command(db, changed, folder, 'scan', {})['file_observations'], 2)
                self.assertEqual(run_command(db, changed, folder, 'pending', {})['outputs_saved'], 1)
                self.assertEqual(export_snapshot(db), live)
                writes = db.total_changes
                report = preview_import(db, seed_path, changed)
                self.assertEqual(db.total_changes, writes)
                self.assertTrue(report['changes'])
                self.assertEqual(export_snapshot(db), live)

                invalid = dict(changed, folder_groups=[{'name':'Invalid','provider':'missing','paths':[]}])
                with self.assertRaisesRegex(ValueError, 'Unknown provider'):
                    import_snapshot(db, seed_path, invalid)
                self.assertEqual(export_snapshot(db), live)

                exported = folder/'export.json'
                export_to(db, exported)
                exported_seed = read_config(exported)
                self.assertEqual(exported_seed, live)
                self.assertEqual(preview_import(db, exported, exported_seed)['changes'], [])
                applied = import_snapshot(db, seed_path, changed, report['baseline'])
                self.assertEqual(applied['changes'], report['changes'])
                self.assertEqual(db.execute('SELECT count(*) FROM file_classifier_output').fetchone()[0], 2)
                self.assertEqual(db.execute("SELECT count(*) FROM file_tag WHERE source='manual'").fetchone()[0], 1)
                self.assertEqual(db.execute('SELECT count(*) FROM classification_run').fetchone()[0], 2)
                with self.assertRaisesRegex(ValueError, 'changed since the preview'):
                    import_snapshot(db, seed_path, changed, report['baseline'])
                import_snapshot(db, exported, exported_seed)
                # Imports retain disabled historical names. Restored live definitions match the export.
                restored = export_snapshot(db)
                self.assertEqual([g for g in restored['folder_groups'] if g['enabled']], live['folder_groups'])
                self.assertEqual(restored['llm'], live['llm'])

