import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import tempfile
import unittest
from pathlib import Path
from threading import get_ident
from unittest.mock import patch

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from filecat.__main__ import edit_tag
from filecat.backends import BackendError, Result
from filecat.catalog import configure, groups, scan
from filecat.desktop import Blocked, router, seed_providers
from filecat.runner import run_command
from ui.context import Context
from ui.workers import Commands


class WorkerTests(unittest.TestCase):
    def test_routing_refusal_and_targeted_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inputs = root/'inputs'
            inputs.mkdir()
            path = inputs/'sample.txt'
            path.write_text('example')
            config = {
                'folder_groups':[{'name':'Inputs','paths':[{'path':'inputs'}]}],
                'llm': {'default':'local','profiles':{
                    'local':{'backend':'ollama','model':'test'},'cloud':{'backend':'codex'}}},
                'classifiers':[dict(name='tags',method='llm',file_types=['*'],version=1,
                                    initial_tagger=True,prompt_or_handler='classify',output_schema={'type':'array'})],
            }
            context = Context(root/'db.sqlite3',config,root,None)
            with context.open() as db:
                configure(db,root/'config.json',config)
                seed_providers(db,config)
                with db:
                    db.execute('INSERT INTO folder_route SELECT group_id,root_path,1,NULL FROM folder_group_path')
                scan(db,groups(db,[]))
                file = dict(db.execute('SELECT * FROM file').fetchone(),method='llm')
                cloud = db.execute("SELECT provider_id FROM llm_provider WHERE name='cloud'").fetchone()[0]
                with self.assertRaises(Blocked):
                    router(db,config,cloud)(file)
                with patch('filecat.runner.execute',side_effect=BackendError('sensitive response',issue_type='refused')) as call:
                    run_command(db,config,root,'pending',{})
                    run_command(db,config,root,'pending',{})
                    self.assertEqual(call.call_count,1)
                issue = db.execute('SELECT * FROM current_issue').fetchone()
                self.assertEqual(issue['issue_type'],'refused')
                self.assertNotIn('sensitive response',issue['message'])
                edit_tag(db,'exclude',path,'example')
                target = {'file':file['file_id'],'classifier':issue['classifier_id']}
                with patch('filecat.runner.execute',return_value=Result(['example'],'ollama','test')):
                    self.assertEqual(run_command(db,config,root,'review',target)['outputs_saved'],1)
                with patch('filecat.runner.execute',return_value=Result({},'ollama','test')):
                    self.assertEqual(run_command(db,config,root,'classifier',target)['failures'],1)
                self.assertEqual(db.execute('SELECT count(*) FROM current_classifier_output').fetchone()[0],1)
                self.assertEqual(db.execute("SELECT state FROM file_tag WHERE source='manual'").fetchone()[0],'excluded')

    def test_run_can_stop_and_resume_on_separate_connection(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inputs = root/'inputs'
            inputs.mkdir()
            (inputs/'a.txt').write_text('a')
            (inputs/'b.txt').write_text('b')
            context = Context(root/'db.sqlite3',{},root,Commands())
            config = {'folder_groups':[{'name':'Inputs','paths':[{'path':'inputs'}]}],
                      'classifiers':[dict(name='tags',method='rule',file_types=['*'],version=1,
                                          initial_tagger=True,prompt_or_handler='["sample"]',output_schema={'type':'array'})]}
            with context.open() as db:
                configure(db,root/'config.json',config)
            command = context.operation('classify',{})
            main_thread = get_ident()
            loop = QEventLoop()
            events, results, thread_ids = [],[],[]
            def execute(db,cancel,emit):
                thread_ids.append(get_ident())
                def progress(event):
                    emit(event)
                    if event['type']=='output_saved':
                        cancel.set()
                return command(db,cancel,progress)
            service = context.commands
            service.progress.connect(events.append)
            service.succeeded.connect(results.append)
            service.busy.connect(lambda active: None if active else loop.quit())
            self.assertTrue(context.submit(execute))
            self.assertFalse(context.submit(execute))
            timer = QTimer(singleShot=True)
            timer.timeout.connect(loop.quit)
            timer.start(5000)
            loop.exec()
            self.assertIsNone(service.worker)
            self.assertNotEqual(thread_ids,[main_thread])
            self.assertEqual(results[0]['stop_reason'],'cancelled')
            self.assertEqual(results[0]['outputs_saved'],1)
            self.assertIn('scan_started',[event['type'] for event in events])
            self.assertTrue(context.submit(context.operation('pending',{})))
            timer.start(5000)
            loop.exec()
            self.assertEqual(results[1]['outputs_saved'],1)

