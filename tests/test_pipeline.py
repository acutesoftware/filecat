import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filecat.__main__ import edit_tag, search
from filecat.backends import BackendError, Result, execute
from filecat.catalog import configure, connect, groups, scan
from filecat.locations import DEFAULT_CONFIG, PROJECT, output_folder, output_path, read_config
from filecat.runner import run


class PipelineTests(unittest.TestCase):
    def setUp(self):
        if 'FILECAT_TEST_OUTPUT' in os.environ:
            test_dir = Path(os.environ['FILECAT_TEST_OUTPUT'])
        else:
            config_path = DEFAULT_CONFIG if DEFAULT_CONFIG.is_file() else DEFAULT_CONFIG.with_name('filecat.example.json')
            test_dir = output_path(output_folder(config_path, read_config(config_path)), 'tests')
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
        return run(self.db, groups(self.db, []), duration, 10, 1, None)

    def current(self):
        return {row[0] for row in self.db.execute('SELECT classifier_name FROM current_classifier_output')}

    def test_cli_routes_outputs_and_skips_them_when_scanning(self):
        self.config['output_folder'] = 'pictures/outputs'
        self.config['folder_groups'] = [{'name': 'Pictures', 'paths': [{'path': 'pictures'}]}]
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')
        command = [sys.executable, '-B', '-m', 'filecat']
        options = {'cwd': PROJECT, 'capture_output': True, 'text': True}
        subprocess.run([*command, 'configure', str(self.config_path)], check=True, **options)
        command += ['--config', str(self.config_path)]
        folder = self.image.parent / 'outputs'
        self.assertTrue((folder / 'filecat.sqlite3').is_file())
        self.assertTrue((folder / 'filecat.log').is_file())
        scan_result = subprocess.run([*command, 'scan'], check=True, **options)
        self.assertEqual(json.loads(scan_result.stdout), {'file_observations': 1})
        rejected = subprocess.run([*command, '--db', '../escape.sqlite3', 'runs'], **options)
        self.assertEqual(rejected.returncode, 1)
        self.assertFalse((folder.parent / 'escape.sqlite3').exists())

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
            summary = self.run_nightly()
        self.assertEqual((summary['stop_reason'], summary['reported_tokens']), ('codex_limit', 5))
        self.assertEqual(self.run_nightly()['outputs_saved'], 2)

    def test_deadline_leaves_work_for_next_run(self):
        with patch('filecat.runner.time.perf_counter', side_effect=[0, 2]):
            self.assertEqual(self.run_nightly(duration=1)['stop_reason'], 'time_limit')
        self.assertEqual(self.run_nightly()['outputs_saved'], 2)

    def test_python_handler_runs_in_a_subprocess(self):
        result = execute({'method': 'python', 'prompt_or_handler': 'os:fspath', 'path': str(self.image)},
                         timeout=10, model=None, output_dir=self.root)
        self.assertEqual(result.value, str(self.image))

    def test_codex_adapter_reads_structured_output_and_tokens(self):
        job = {'method': 'llm', 'prompt_or_handler': 'Tag the image', 'path': str(self.image),
               'size_bytes': 13, 'file_type': 'image', 'output_schema_json': '{"type":"object"}'}

        def fake_codex(command, **options):
            self.assertEqual(command[0], sys.executable)
            output = Path(command[command.index('--output-last-message') + 1])
            output.write_text('{"tags":[]}', encoding='utf-8')
            self.assertEqual(command[command.index('--image') + 1], str(self.image))
            self.assertEqual(options['timeout'], 10)
            self.assertEqual(output.parent.parent, self.root)
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps({
                'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 2},
            }), stderr='')

        with patch.dict('os.environ', {'FILECAT_CODEX': 'codex'}), \
             patch('filecat.backends.subprocess.run', side_effect=fake_codex):
            result = execute(job, timeout=10, model='example-model', output_dir=self.root,
                             codex_exe_path=sys.executable)
        self.assertEqual(result, Result({'tags': []}, 'codex', 'example-model', 12))
        with self.assertRaisesRegex(BackendError, 'CODEX_EXE_PATH was not found'):
            execute(job, timeout=10, model=None, codex_exe_path=str(self.root / 'missing.exe'))
