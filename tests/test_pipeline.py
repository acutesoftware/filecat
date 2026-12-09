import base64
import json
import os
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from filecat.__main__ import edit_tag, search
from filecat.backends import BackendError, LLMSettings, Result, execute, llm_settings
from filecat.catalog import SCHEMA_VERSION, configure, connect, groups, path_key, scan
from filecat.images import image_sizes
from filecat.locations import DEFAULT_CONFIG, PROJECT, output_folder, output_path, read_config
from filecat.runner import run


class PipelineTests(unittest.TestCase):
    def setUp(self):
        if 'FILECAT_TEST_OUTPUT' in os.environ:
            test_dir = Path(os.environ['FILECAT_TEST_OUTPUT'])
        else:
            folder = output_folder(DEFAULT_CONFIG, read_config(DEFAULT_CONFIG) if DEFAULT_CONFIG.is_file() else {})
            test_dir = output_path(folder, 'tests')
        test_dir.mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=test_dir)
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.image = self.root / 'pictures' / 'sample.png'
        self.image.parent.mkdir()
        self.image.write_bytes(b'image fixture')
        self.db = connect(self.root / 'test.sqlite3')
        self.addCleanup(self.db.close)
        self.config_path = self.root / 'config.json'
        self.config = {
            'folder_groups': [
                {'name': 'Pictures', 'paths': [{'path': 'pictures'}]},
                {'name': 'Overlap', 'paths': [{'path': 'pictures', 'recursive': False}]},
            ],
            'tags': {'world of warcraft': ['wow']},
            'classifiers': [
                {'name': 'tags', 'method': 'rule', 'version': 1, 'file_types': ['image'],
                 'initial_tagger': True, 'prompt_or_handler': '[" WoW ", "Screenshot"]',
                 'output_schema': {'type': 'array', 'items': {'type': 'string'}}},
                {'name': 'details', 'method': 'rule', 'version': 1, 'file_types': ['image'],
                 'required_tags': ['world of warcraft', 'screenshot'],
                 'prompt_or_handler': '"unknown"', 'output_schema': {'type': 'string'}},
            ],
        }
        self.configure()

    def configure(self):
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        configure(self.db, self.config_path)

    def run_nightly(self, duration=30):
        return run(self.db, groups(self.db, []), duration, 10, 1)

    def current(self):
        return {row[0] for row in self.db.execute('SELECT classifier_name FROM current_classifier_output')}

    def test_cli_routes_outputs_and_skips_them_when_scanning(self):
        self.config['output_folder'] = 'pictures/outputs'
        self.config['folder_groups'] = [{'name': 'Pictures', 'paths': [{'path': 'pictures'}]}]
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        command = [sys.executable, '-B', '-m', 'filecat']
        options = {'cwd': PROJECT, 'capture_output': True, 'text': True}
        subprocess.run([*command, 'configure', str(self.config_path), '--apply'], check=True, **options)
        command += ['--config', str(self.config_path)]
        folder = self.image.parent / 'outputs'
        self.assertTrue((folder / 'filecat.sqlite3').is_file())
        self.assertTrue((folder / 'filecat.log').is_file())
        scan_result = subprocess.run([*command, 'scan'], check=True, **options)
        self.assertEqual(json.loads(scan_result.stdout), {'file_observations': 1})
        rejected = subprocess.run([*command, '--db', '../escape.sqlite3', 'runs'], **options)
        self.assertEqual(rejected.returncode, 1)
        self.assertFalse((folder.parent / 'escape.sqlite3').exists())
        inbox = folder / 'inbox'
        inbox.mkdir()
        (inbox / 'notes.txt').write_text('A sample document.', encoding='utf-8')
        self.config['folder_groups'].append({'name': 'Inbox', 'paths': [{'path': 'pictures/outputs/inbox'}]})
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        subprocess.run([*command, 'import-config', str(self.config_path), '--apply'], check=True, **options)
        scan_result = subprocess.run([*command, 'scan', '--group', 'Inbox'], check=True, **options)
        self.assertEqual(json.loads(scan_result.stdout), {'file_observations': 1})
        subprocess.run([*command, 'scan', '--group', 'Pictures'], check=True, **options)
        search_result = subprocess.run([*command, 'search'], check=True, **options)
        self.assertEqual(len(json.loads(search_result.stdout)), 2)

    def test_overlap_unknown_and_manual_override(self):
        self.assertEqual(self.run_nightly()['outputs_saved'], 2)
        self.assertEqual(len(search(self.db, [' WOW ', 'screenshot'])), 1)
        self.assertEqual(self.current(), {'tags', 'details'})
        edit_tag(self.db, 'exclude', self.image, 'wow')
        self.assertEqual(search(self.db, ['world of warcraft']), [])
        self.assertEqual(self.current(), {'tags'})
        self.assertEqual(self.db.execute('SELECT count(*) FROM file_classifier_output').fetchone()[0], 2)
        edit_tag(self.db, 'clear', self.image, 'wow')
        self.assertEqual(self.run_nightly()['outputs_saved'], 0)
        self.assertEqual(self.current(), {'tags', 'details'})

    def test_cli_bootstraps_missing_and_schema_only_catalogs(self):
        self.config['output_folder'] = 'outputs'
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        command = [sys.executable, '-B', '-m', 'filecat', '--config', str(self.config_path)]
        options = {'cwd': PROJECT, 'check': True, 'capture_output': True, 'text': True}
        result = subprocess.run([*command, 'run', '--group', 'Pictures'], **options)
        self.assertEqual(json.loads(result.stdout)['outputs_saved'], 2)

        legacy_path = self.root / 'outputs' / 'schema-only.sqlite3'
        with closing(connect(legacy_path)) as db:
            db.executescript('DROP TABLE catalog_configuration; PRAGMA user_version = 3;')
        result = subprocess.run([*command, '--db', legacy_path.name, 'scan', '--group', 'Pictures'], **options)
        self.assertEqual(json.loads(result.stdout)['file_observations'], 1)

        self.config['folder_groups'] = []
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        result = subprocess.run([*command, 'run', '--group', 'Pictures'], **options)
        self.assertEqual(json.loads(result.stdout)['outputs_saved'], 0)
        result = subprocess.run([*command, 'run', '--group', 'Pictures', '--no-scan', '--reclassify'], **options)
        self.assertEqual(json.loads(result.stdout)['files_requeued'], 1)
        self.assertEqual(json.loads(result.stdout)['outputs_saved'], 1)

    def test_v5_thumbnail_table_is_migrated_into_file(self):
        legacy_path = self.root / 'legacy.sqlite3'
        with closing(sqlite3.connect(legacy_path)) as legacy:
            legacy.executescript('''
                CREATE TABLE file (
                    file_id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, file_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL, modified_at INTEGER NOT NULL,
                    file_revision INTEGER NOT NULL DEFAULT 1, llm_tags_done TEXT NOT NULL DEFAULT 'N',
                    last_seen_at TEXT NOT NULL, is_present INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE file_thumbnail (
                    file_id INTEGER PRIMARY KEY, file_revision INTEGER NOT NULL,
                    width INTEGER NOT NULL, height INTEGER NOT NULL, thumbnail BLOB NOT NULL
                );
                INSERT INTO file VALUES (1, 'legacy.png', 'image', 3, 1, 2, 'N', 'now', 1);
                INSERT INTO file_thumbnail VALUES (1, 2, 64, 64, X'89504E47');
                PRAGMA user_version = 5;
            ''')
            legacy.commit()
        with closing(connect(legacy_path)) as migrated:
            row = migrated.execute('''SELECT thumbnail, thumbnail_width, thumbnail_height,
                                      thumbnail_revision FROM file''').fetchone()
            self.assertEqual(tuple(row), (b'\x89PNG', 64, 64, 2))
            self.assertIsNone(migrated.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'file_thumbnail'"
            ).fetchone())
            self.assertEqual(migrated.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)

    def test_wildcard_tagger_handles_new_types_and_preserves_exact_precedence(self):
        self.run_nightly()
        self.config['classifiers'].append({
            'name': 'general', 'method': 'rule', 'version': 1, 'file_types': ['*'],
            'initial_tagger': True, 'prompt_or_handler': '["docs"]', 'output_schema': {'type': 'array'},
        })
        self.configure()
        text_file = self.image.parent / 'notes.custom'
        text_file.write_text('Document text', encoding='utf-8')
        self.assertEqual(self.run_nightly()['outputs_saved'], 1)
        self.assertEqual([row['file_type'] for row in search(self.db, ['docs'])], ['custom'])
        self.assertEqual([row['file_type'] for row in search(self.db, ['screenshot'])], ['image'])
        self.config['classifiers'][-1].update(version=2, prompt_or_handler='["misc"]')
        self.configure()
        self.assertEqual(search(self.db, ['docs']), [])
        self.assertEqual(self.run_nightly()['outputs_saved'], 1)

    def test_file_tags_view_lists_present_files_with_effective_tags(self):
        scan(self.db, groups(self.db, []))

        def row():
            return tuple(self.db.execute('SELECT filename, llm_tags_done, path, tags FROM u_file_tags').fetchone())

        self.assertEqual(row(), ('sample.png', 'N', path_key(self.image), '[]'))
        self.run_nightly()
        self.assertEqual(json.loads(row()[3]), ['screenshot', 'world of warcraft'])
        edit_tag(self.db, 'exclude', self.image, 'wow')
        self.assertEqual(json.loads(row()[3]), ['screenshot'])
        self.image.unlink()
        scan(self.db, groups(self.db, []))
        self.assertEqual(self.db.execute('SELECT count(*) FROM u_file_tags').fetchone()[0], 0)

    def test_runner_finishes_pending_classifiers_for_each_file_in_order(self):
        from threading import Event

        self.config['classifiers'] = [
            self.config['classifiers'][0],
            dict(name='image_description', method='rule', version=1, file_types=['image'],
                 prompt_or_handler='{"description":"sample"}', output_schema={'type':'object'}),
            self.config['classifiers'][1],
        ]
        self.configure()
        other = self.image.with_name('second.png')
        with Image.new('RGB', (16, 16)) as fixture:
            fixture.save(self.image)
            fixture.save(other)
        scan(self.db, groups(self.db, []))
        cancel = Event()
        saved = []

        def progress(event):
            if event['type'] == 'output_saved':
                saved.append((event['file_id'], event['classifier']))
                if len(saved) == 1:
                    cancel.set()

        run_ids = groups(self.db, [])
        first = run(self.db, run_ids, 30, 10, 5, scan_first=False, cancel=cancel, progress=progress)
        self.assertEqual(first['stop_reason'], 'cancelled')
        first_file, name = saved[0]
        self.assertEqual(name, 'tags')
        second = run(self.db, run_ids, 30, 10, 5, scan_first=False, progress=progress)
        self.assertEqual(second['outputs_saved'], 5)
        self.assertEqual(saved[:3], [(first_file, name) for name in ('tags', 'image_description', 'details')])
        second_file = saved[3][0]
        self.assertNotEqual(first_file, second_file)
        self.assertEqual(saved[3:], [(second_file, name) for name in ('tags', 'image_description', 'details')])

    def test_categories_and_image_descriptions_are_saved_separately(self):
        example = read_config(PROJECT / 'filecat.example.json')
        self.config['classifiers'] = example['classifiers']
        self.configure()
        with Image.new('RGB', (1200, 800), 'red') as original:
            original.save(self.image)
        (self.image.parent / 'notes.txt').write_text('Notes', encoding='utf-8')
        images = image_sizes({'IMAGE_SIZE_INITIAL': '960x768', 'IMAGE_SIZE_DESCRIBE': '512x400'})

        def classify_fixture(job, *args, **kwargs):
            if job['name'] == 'image_description':
                self.assertEqual(job['file_type'], 'image')
                self.assertEqual((job['llm_preview_width'], job['llm_preview_height']), (960, 768))
                return Result({'description': 'A plate on a dinner table.'}, 'ollama')
            if job['file_type'] == 'image':
                self.assertEqual((job['llm_preview_width'], job['llm_preview_height']), (960, 768))
            if job['name'] == 'HAS_TEXT':
                self.assertEqual(job['file_type'], 'image')
                return Result({'HAS_TEXT': 'Y'}, 'ollama')
            if job['name'] == 'gettext':
                self.assertEqual(job['file_type'], 'image')
                self.assertIn('HAS_TEXT', self.current())
                return Result({'text': 'DINNER\nMENU'}, 'ollama')
            category = 'photos' if job['file_type'] == 'image' else 'docs'
            return Result({'category': category, 'tags': ['Dinner table']}, 'ollama')

        with patch('filecat.runner.execute', side_effect=classify_fixture):
            self.assertEqual(run(self.db, groups(self.db, []), 30, 10, 1, images=images)['outputs_saved'], 5)
        self.assertEqual(len(search(self.db, ['photos', 'dinner table'])), 1)
        tags = self.db.execute('SELECT tags FROM u_file_tags WHERE filename = ?', (self.image.name,)).fetchone()['tags']
        self.assertEqual(json.loads(tags), ['dinner table', 'photos'])
        description, = self.db.execute(
            "SELECT output_json FROM current_classifier_output WHERE classifier_name = 'image_description'"
        ).fetchall()
        self.assertEqual(json.loads(description['output_json']), {'description': 'A plate on a dinner table.'})
        text = self.db.execute(
            "SELECT output_json FROM current_classifier_output WHERE classifier_name = 'gettext'"
        ).fetchone()[0]
        self.assertEqual(json.loads(text), {'text': 'DINNER\nMENU'})
        thumb, = self.db.execute('SELECT width, height, thumbnail, has_text FROM u_image_thumbnails').fetchall()
        self.assertEqual((thumb['width'], thumb['height'], thumb['has_text']), (128, 128, 'Y'))
        with Image.open(BytesIO(thumb['thumbnail'])) as preview:
            self.assertEqual((preview.format, preview.size, preview.getpixel((64, 64))),
                             ('PNG', (128, 128), (255, 0, 0)))
        stored = self.db.execute('SELECT thumbnail FROM file WHERE path = ?',
                                 (path_key(self.image),)).fetchone()['thumbnail']
        exposed = self.db.execute('SELECT thumbnail FROM u_file_tags WHERE path = ?',
                                  (path_key(self.image),)).fetchone()['thumbnail']
        self.assertEqual(stored, exposed)

        with Image.new('RGB', (800, 600), 'blue') as updated:
            updated.save(self.image)
        scan(self.db, groups(self.db, []), thumbnail_size=(40, 32))
        thumb = self.db.execute('SELECT thumbnail, has_text FROM u_image_thumbnails').fetchone()
        self.assertIsNone(thumb['has_text'])
        self.assertNotIn('gettext', self.current())
        with Image.open(BytesIO(thumb['thumbnail'])) as preview:
            self.assertEqual((preview.size, preview.getpixel((20, 16))), ((40, 32), (0, 0, 255)))

    def test_gettext_requires_current_positive_detection_even_on_explicit_reruns(self):
        definitions = read_config(PROJECT / 'filecat.example.json')['classifiers']
        self.config['classifiers'] = [item for item in definitions if item['name'] in ('HAS_TEXT', 'gettext')]
        self.configure()
        with Image.new('RGB', (16, 16)) as photo:
            photo.save(self.image)
        group_ids = groups(self.db, [])
        scan(self.db, group_ids)
        target = tuple(self.db.execute('''SELECT file_id, classifier_id FROM file, classifier
                                         WHERE name='gettext' ''').fetchone())

        def run_gettext():
            with patch('filecat.runner.execute') as execute:
                summary = run(self.db, group_ids, 10, 5, 5, scan_first=False, target=target)
                execute.assert_not_called()
                self.assertEqual(summary['outputs_saved'], 0)

        run_gettext()
        with patch('filecat.runner.execute', return_value=Result({'HAS_TEXT': 'N'}, 'ollama')) as execute:
            self.assertEqual(self.run_nightly()['outputs_saved'], 1)
            self.assertEqual(execute.call_args.args[0]['name'], 'HAS_TEXT')
        run_gettext()
        with patch('filecat.runner.execute', side_effect=[
                Result({'HAS_TEXT': 'Y'}, 'ollama'), Result({'text': 'SAMPLE'}, 'ollama')]) as execute:
            self.assertEqual(run(self.db, group_ids, 10, 5, 5, target=(target[0], None))['outputs_saved'], 2)
            self.assertEqual([call.args[0]['name'] for call in execute.call_args_list], ['HAS_TEXT', 'gettext'])
        self.config['classifiers'][0]['version'] += 1
        self.configure()
        run_gettext()
        self.assertNotIn('gettext', self.current())

    def test_file_change_and_new_prompt_invalidate_automatic_tags(self):
        self.run_nightly()
        edit_tag(self.db, 'add', self.image, 'manual')
        self.image.write_bytes(b'changed fixture size')
        scan(self.db, groups(self.db, []))
        self.assertEqual(search(self.db, ['manual'])[0]['file_revision'], 2)
        self.assertEqual(search(self.db, ['wow']), [])
        self.assertEqual(self.current(), set())
        self.assertEqual(self.run_nightly()['outputs_saved'], 2)
        self.config['classifiers'][0].update(version=2, prompt_or_handler='[]')
        self.configure()
        self.assertEqual(search(self.db, ['wow']), [])
        self.assertEqual(self.run_nightly()['outputs_saved'], 1)
        self.assertEqual(search(self.db, ['manual'])[0]['llm_tags_done'], 'Y')
        self.image.unlink()
        scan(self.db, groups(self.db, []))
        self.assertEqual(search(self.db, []), [])

    def test_invalid_response_and_usage_limit_leave_work_pending(self):
        with patch('filecat.runner.execute', return_value=Result({'invalid': True}, 'codex', tokens=3)):
            summary = self.run_nightly()
        self.assertEqual((summary['outputs_saved'], summary['failures'], summary['reported_tokens']), (0, 1, 3))
        self.assertEqual(search(self.db, [])[0]['llm_tags_done'], 'N')
        with patch('filecat.runner.execute', side_effect=BackendError('usage limit', 5, True)):
            self.assertEqual(self.run_nightly()['outputs_saved'], 0)
            summary = run(self.db, groups(self.db, []), 30, 10, 1, scan_first=False, review=True)
        self.assertEqual((summary['stop_reason'], summary['reported_tokens']), ('codex_limit', 5))
        self.assertEqual(run(self.db, groups(self.db, []), 30, 10, 1, scan_first=False, review=True)['outputs_saved'], 1)
        self.assertEqual(self.run_nightly()['outputs_saved'], 1)

    def test_deadline_leaves_work_for_next_run(self):
        with patch('filecat.runner.time.perf_counter', side_effect=[0, 2]):
            self.assertEqual(self.run_nightly(duration=1)['stop_reason'], 'time_limit')
        self.assertEqual(self.run_nightly()['outputs_saved'], 2)

    def test_python_handler_runs_in_a_subprocess(self):
        result = execute({'method': 'python', 'prompt_or_handler': 'os:fspath', 'path': str(self.image)},
                         timeout=10, output_dir=self.root)
        self.assertEqual(result.value, str(self.image))

    def test_codex_adapter_reads_structured_output_and_tokens(self):
        with Image.new('RGB', (1200, 800), 'red') as original:
            original.save(self.image)
        job = self.ollama_job(preview_size=(512, 512))

        def fake_codex(command, **options):
            self.assertEqual(command[0], sys.executable)
            output = Path(command[command.index('--output-last-message') + 1])
            output.write_text('{"tags":[]}', encoding='utf-8')
            preview_path = Path(command[command.index('--image') + 1])
            self.assertEqual(preview_path, self.root / job['llm_preview_path'])
            with Image.open(preview_path) as preview:
                self.assertEqual(preview.size, (512, 341))
            self.assertEqual(options['timeout'], 10)
            self.assertEqual(output.parent.parent, self.root)
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({
                'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 2},
            }), stderr='')

        with patch.dict('os.environ', {'FILECAT_CODEX': 'codex'}), \
             patch('filecat.backends.subprocess.run', side_effect=fake_codex):
            result = execute(job, timeout=10, output_dir=self.root,
                             llm=LLMSettings('codex', 'example-model', codex_exe_path=sys.executable))
        self.assertEqual(result, Result({'tags': []}, 'codex', 'example-model', 12))
        with self.assertRaisesRegex(BackendError, 'CODEX_EXE_PATH was not found'):
            execute(job, timeout=10, output_dir=self.root,
                    llm=LLMSettings('codex', None, codex_exe_path=str(self.root / 'missing.exe')))

    def ollama_job(self, preview_size=(1024,1024)):
        from filecat.images import ImageSizes
        scan(self.db, groups(self.db, []), sizes=ImageSizes(initial=preview_size))
        row = dict(self.db.execute('SELECT * FROM file WHERE file_type=\'image\'').fetchone())
        return {**row, 'method': 'llm', 'prompt_or_handler': 'Return {"tags":["photos"]}.',
                'output_schema_json': json.dumps({'type': 'object', 'properties': {
                    'tags': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1}},
                    'required': ['tags'], 'additionalProperties': False})}

    def test_default_ollama_sends_image_and_schema_without_cloud_fallback(self):
        with Image.new('RGB', (4608, 3456), 'red') as full_size_photo:
            full_size_photo.save(self.image)
        job = self.ollama_job()
        with patch('filecat.backends.HTTPConnection') as http, patch('filecat.backends.codex') as cloud:
            connection = http.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"message":{"content":"{\\"tags\\":[\\"photos\\"]}"}, "eval_count":7}'
            result = execute(job, timeout=10, output_dir=self.root)
            method, route, body, _headers = connection.request.call_args.args
            request = json.loads(body)
            self.assertEqual((method, route, request['model']), ('POST', '/api/chat', 'qwen3.5:9b'))
            self.assertEqual(request['options']['num_ctx'], 8192)
            self.assertEqual(request['format'], json.loads(job['output_schema_json']))
            with Image.open(BytesIO(base64.b64decode(request['messages'][0]['images'][0]))) as preview:
                self.assertEqual(preview.size, (1024, 768))
            with Image.open(self.image) as original:
                self.assertEqual(original.size, (4608, 3456))
            self.assertEqual(result, Result({'tags': ['photos']}, 'ollama', 'qwen3.5:9b', 7))
            settings = llm_settings({'llm': {'profiles': {'local': {'backend': 'ollama',
                                      'model': 'qwen3.5:9b', 'num_ctx': 12288}}}}, 'local')
            execute(job, timeout=10, output_dir=self.root, llm=settings)
            self.assertEqual(json.loads(connection.request.call_args.args[2])['options']['num_ctx'], 12288)
            connection.request.side_effect = ConnectionRefusedError
            with self.assertRaisesRegex(BackendError, 'Could not connect'):
                execute(job, timeout=10, output_dir=self.root)
            cloud.assert_not_called()

    @unittest.skipUnless(os.environ.get('FILECAT_LIVE_OLLAMA'), 'enable with filecat test --live-ollama')
    def test_live_ollama_classifies_synthetic_image(self):
        def chunk(name, data):
            return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))

        self.image.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 64, 64, 8, 2, 0, 0, 0))
                               + chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\0\0' * 64) * 64))
                               + chunk(b'IEND', b''))
        config_path, profile = json.loads(os.environ['FILECAT_LIVE_OLLAMA'])
        settings = llm_settings(read_config(Path(config_path)), profile)
        self.assertEqual(settings.backend, 'ollama')
        self.assertTrue(settings.vision)
        example = read_config(PROJECT / 'filecat.example.json')
        self.config['classifiers'] = example['classifiers']
        self.config['tags'] = example['tags']
        self.configure()
        summary = run(self.db, groups(self.db, []), 180, 180, 1, llm=settings)
        self.assertEqual(summary['outputs_saved'], 3)
        outputs = {row['classifier_name']: row for row in self.db.execute('SELECT * FROM current_classifier_output')}
        result = outputs['file_category']
        self.assertEqual(result['backend'], 'ollama')
        self.assertEqual(result['model'].removesuffix(':latest'), settings.model.removesuffix(':latest'))
        output = json.loads(result['output_json'])
        self.assertIn(output['category'], example['tags'])
        self.assertTrue(output['tags'])
        description = json.loads(outputs['image_description']['output_json'])['description']
        self.assertTrue(description and 'red' in description.lower())
        self.assertEqual(json.loads(outputs['HAS_TEXT']['output_json']), {'HAS_TEXT': 'N'})
