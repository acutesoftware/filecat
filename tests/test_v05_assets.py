import base64
import json
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from filecat.backends import BackendError
from filecat.catalog import cleanup_orphan_previews, configure, connect, groups, refresh_image_assets, scan
from filecat.desktop import Blocked, router, seed_providers
from filecat.images import ImageSizes, preview_path
from filecat.runner import Cancelled, run_command, safe_issue_message


class PreviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.input = self.base/'inputs'
        self.input.mkdir()
        self.image = self.input/'photo.png'
        self.db = connect(self.base/'db.sqlite3')
        self.addCleanup(self.db.close)
        configure(self.db, self.base/'seed.json', {
            'folder_groups': [{'name':'All', 'paths':[{'path': str(self.base)}]}],
        })
        self.gids = groups(self.db, [])

    def row(self):
        return dict(self.db.execute("SELECT * FROM file WHERE path LIKE '%/photo.png'").fetchone())

    def make_image(self, size=(128, 64)):
        with Image.new('RGBA', size, (255, 0, 0, 0)) as image:
            image.save(self.image)

    def test_one_decode_skips_unchanged_regenerates_missing_dimensions_and_revision(self):
        self.make_image()
        with patch('filecat.images.Image.open', wraps=Image.open) as decode:
            scan(self.db, self.gids)
            self.assertEqual(decode.call_count, 1)
            before = self.row()
            preview = self.base/before['llm_preview_path']
            self.assertEqual(preview.name, f"{before['file_id']}-1.jpg")
            self.assertTrue(before['thumbnail'].startswith(b'\x89PNG'))
            self.assertTrue(preview.read_bytes().startswith(b'\xff\xd8'))
            scan(self.db, self.gids)
            self.assertEqual(decode.call_count, 1)
            self.assertFalse(self.db.execute("SELECT 1 FROM file WHERE path LIKE '%/previews/%'").fetchone())
            preview.unlink()
            scan(self.db, self.gids)
            self.assertEqual(decode.call_count, 2)
            self.assertEqual(self.row()['file_revision'], 1)
            sizes = ImageSizes(initial=(96, 96), thumbnail=(20, 20))
            scan(self.db, self.gids, sizes=sizes)
            self.assertEqual(decode.call_count, 3)
            self.assertEqual(self.row()['thumbnail_width'], 20)
            self.assertEqual(self.row()['llm_preview_width'], 96)
            self.make_image((61, 99))
            scan(self.db, self.gids, sizes=sizes)
            self.assertEqual(decode.call_count, 4)
            self.assertEqual(self.row()['llm_preview_revision'], 2)
            self.assertFalse(preview.exists())
        with Image.open(self.base/self.row()['llm_preview_path']) as rendered:
            self.assertEqual(rendered.getpixel((0, 0)), (224, 224, 224))

    def test_preview_failure_persists_and_interrupt_does_not_publish(self):
        self.image.write_bytes(b'invalid')
        with patch('filecat.images.Image.open', wraps=Image.open) as decode:
            scan(self.db, self.gids)
            scan(self.db, self.gids)
            self.assertEqual(decode.call_count, 1)
            self.assertEqual(self.row()['preview_error'], 'Could not decode image safely')
            self.assertEqual(self.row()['preview_error_revision'], 1)
            refresh_image_assets(self.db, self.gids, ImageSizes(), retry_failed=True)
            self.assertEqual(decode.call_count, 2)
            refresh_image_assets(self.db, self.gids, ImageSizes(initial=(300, 300)))
            self.assertEqual(decode.call_count, 3)
        self.make_image()
        with patch.object(Path, 'replace', side_effect=Cancelled):
            with self.assertRaises(Cancelled):
                scan(self.db, self.gids)
        self.assertIsNone(self.row()['llm_preview_path'])
        self.assertEqual(list((self.base/'previews'/'llm').iterdir()), [])
        scan(self.db, self.gids)
        self.assertIsNone(self.row()['preview_error'])
        self.assertTrue((self.base/self.row()['llm_preview_path']).is_file())

    def test_orphan_cleanup_only_removes_unreferenced_managed_names(self):
        self.make_image()
        scan(self.db, self.gids)
        current = self.base/self.row()['llm_preview_path']
        orphan = current.with_name('9999-1.jpg')
        unrelated = current.with_name('customer-photo.jpg')
        nested = current.parent/'nested'
        nested.mkdir()
        for path in (orphan, unrelated, nested/'9999-1.jpg'):
            path.write_bytes(b'fixture')
        self.assertEqual(cleanup_orphan_previews(self.db, self.base), 1)
        self.assertFalse(orphan.exists())
        self.assertTrue(current.exists() and unrelated.exists() and (nested/'9999-1.jpg').exists())

    def test_two_separate_classifiers_share_preview_and_pending_does_not_repair(self):
        self.make_image()
        cfg = {'folder_groups':[{'name':'All','paths':[{'path':str(self.input)}]}],
               'classifiers':[dict(name=name,method='llm',version=1,file_types=['image'],
                                   prompt_or_handler=prompt,output_schema={'type':'object'})
                              for name,prompt in [('alpha','First focused prompt'), ('beta','Second focused prompt')]]}
        configure(self.db, self.base/'seed.json', cfg)
        seed_providers(self.db, cfg)
        scan(self.db, self.gids)
        row = self.row()
        disk_preview = self.base/row['llm_preview_path']
        expected = disk_preview.read_bytes()
        with patch('filecat.images.Image.open', side_effect=AssertionError('must reuse preview')), \
             patch('filecat.backends.HTTPConnection') as http:
            response = http.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"message":{"content":"{}"}}'
            self.assertEqual(run_command(self.db, {}, self.base, 'pending', {})['outputs_saved'], 2)
            queries = [json.loads(call.args[2]) for call in http.return_value.request.call_args_list]
            self.assertEqual(len(queries), 2)
            self.assertNotEqual(queries[0]['messages'][0]['content'], queries[1]['messages'][0]['content'])
            for query in queries:
                self.assertEqual(base64.b64decode(query['messages'][0]['images'][0]), expected)
            disk_preview.unlink()
            self.assertEqual(run_command(self.db, {}, self.base, 'reclassify', {})['failures'], 2)
            self.assertEqual(http.return_value.request.call_count, 2)
            self.assertEqual(self.db.execute("SELECT DISTINCT issue_type FROM current_issue").fetchone()[0], 'blocked')
        with self.assertRaises(ValueError):
            preview_path(self.base, 'previews/llm/../../photo.png')


class RoutingTests(unittest.TestCase):
    def test_disabled_private_roots_prevent_cloud_and_keep_scheduling_separate(self):
        with tempfile.TemporaryDirectory() as temp, closing(connect(Path(temp)/'db.sqlite3')) as db:
            folder = Path(temp)
            public = folder/'docs'
            private = public/'medical'
            private.mkdir(parents=True)
            deeper = private/'research'
            deeper.mkdir()
            disabled = folder/'disabled'
            disabled.mkdir()
            (disabled/'not-scheduled.txt').write_text('synthetic', encoding='utf-8')
            (private/'sample.txt').write_text('synthetic', encoding='utf-8')
            cfg = {'folder_groups': [
                {'name':'Public', 'paths':[{'path':str(public)}]},
                {'name':'Private', 'enabled':False, 'paths':[{'path':str(private)}]},
                {'name':'Conflict', 'enabled':False, 'paths':[{'path':str(private)}]},
                {'name':'More specific', 'enabled':False, 'paths':[{'path':str(deeper)}]},
                {'name':'Disabled ordinary', 'enabled':False, 'paths':[{'path':str(disabled)}]},
            ], 'llm': {'default':'cloud', 'profiles': {
                'cloud':{'backend':'codex'}, 'local':{'backend':'ollama','model':'local-model'},
                'other':{'backend':'ollama','model':'other-model'},
            }}, 'classifiers':[dict(name='classify',method='llm',version=1,file_types=['txt'],
                                     prompt_or_handler='Return object',output_schema={'type':'object'})]}
            configure(db, folder/'seed.json', cfg)
            seed_providers(db, cfg)
            pids = dict(db.execute('SELECT name,provider_id FROM llm_provider'))
            gids = dict(db.execute('SELECT name,group_id FROM folder_group'))
            with db:
                db.executemany('INSERT INTO folder_group_route VALUES (?,?,?)', [
                    (gids['Public'],0,pids['cloud']), (gids['Private'],1,pids['local']),
                    (gids['More specific'],1,pids['other']),
                ])
            self.assertEqual(groups(db, []), [gids['Public']])
            self.assertEqual(scan(db, groups(db, [])), 1)
            route = router(db, {})
            self.assertEqual(len(route.scheduled_roots), 1)
            self.assertEqual(len(route.policy_roots), 5)
            job = dict(db.execute('SELECT * FROM file').fetchone(), method='llm')
            self.assertEqual(route(job)[0], pids['local'])
            self.assertEqual(route(dict(job, path=str(deeper/'sample.txt')))[0], pids['other'])
            self.assertEqual(route(dict(job, path=str(public/'medical-notes.txt')))[0], pids['cloud'])
            with self.assertRaisesRegex(Blocked, 'local-only'):
                router(db, {}, pids['cloud'])(job)
            with patch('filecat.backends.codex') as cloud, patch('filecat.backends.ollama') as local:
                from filecat.backends import Result
                local.return_value = Result({}, 'ollama')
                self.assertEqual(run_command(db, {}, folder, 'pending', {})['outputs_saved'], 1)
                cloud.assert_not_called()
                local.assert_called_once()
            with db:
                db.execute('UPDATE llm_provider SET enabled=0 WHERE provider_id=?',
                           (pids['local'],))
            with self.assertRaises(Blocked):
                route(job)
            with patch('filecat.backends.codex') as cloud, patch('filecat.backends.ollama') as local:
                self.assertEqual(run_command(db, {}, folder, 'reclassify', {})['failures'], 1)
                cloud.assert_not_called()
                local.assert_not_called()
            with db:
                db.execute('UPDATE llm_provider SET enabled=1 WHERE provider_id=?', (pids['local'],))
                db.execute('INSERT INTO folder_group_route VALUES (?,?,?)', (gids['Conflict'],1,pids['other']))
            with self.assertRaisesRegex(Blocked, 'Conflicting equally specific'):
                route(job)

    def test_provider_error_summary_retains_cause_without_response_content(self):
        self.assertEqual(safe_issue_message(BackendError('SECRET prompt base64', issue_type='invalid_output')),
                         'Provider returned invalid structured output')
        self.assertEqual(safe_issue_message(subprocess.TimeoutExpired(['secret'], 180)),
                         'Provider timed out after 180 seconds')
        from filecat.backends import execute
        with tempfile.TemporaryDirectory() as temp, patch('filecat.backends.HTTPConnection') as http:
            path = Path(temp)/'sample.txt'
            path.write_text('sample', encoding='utf-8')
            response = http.return_value.getresponse.return_value.__enter__.return_value
            response.status = 404
            response.read.return_value = b'{"error":"model not found\nSECRET_TOKEN copied from prompt"}'
            with self.assertRaises(BackendError) as error:
                execute({'path':str(path), 'file_type':'txt', 'size_bytes':6, 'method':'llm',
                         'prompt_or_handler':'sample', 'output_schema_json':'{}'}, 5)
            self.assertEqual(safe_issue_message(error.exception),
                             'Ollama qwen3.5:9b returned HTTP 404: model not found')

