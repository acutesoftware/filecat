import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from threading import Event

from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QLineEdit, QMessageBox, QPushButton

from filecat.catalog import configure, groups, scan
from filecat.desktop import seed_providers
from ui.context import Context
from ui.classifiers_page import activate_version, save_version
from ui.classifiers_page import Classifiers
from ui.main_window import MainWindow
from ui.workers import Commands


class PageTests(unittest.TestCase):
    def test_file_detail_reads_large_preview_in_worker_without_opening_original(self):
        from PIL import Image

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            with Image.new('RGB', (400, 200), 'red') as image:
                image.save(source/'example.png')
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {'folder_groups':[{'name':'Images','paths':[{'path':'inputs'}]}]})
                scan(db, groups(db, []))
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            self.assertEqual(window.names, ['Home', 'Browse', 'Review', 'History', 'Setup'])
            with patch('filecat.images.Image.open', side_effect=AssertionError('original image decode on GUI thread')):
                window.open_issue(1)
                self.assertTrue(window.detail.preview_pool.waitForDone(5000))
            app.processEvents()
            self.assertGreater(window.detail.preview.widget().pixmap().width(), 128)
            window.close()

    def test_setup_import_requires_preview_and_explicit_apply(self):
        import json
        from filecat.configuration import initialize_configuration

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = root/'seed.json'
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                initialize_configuration(db, seed, {})
            seed.write_text(json.dumps({'folder_groups':[{'name':'Imported','paths':[{'path':'source'}]}]}),
                            encoding='utf-8')
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            window.nav.setCurrentRow(4)
            window.setup.setCurrentIndex(5)
            page = window.setup.currentWidget()
            self.assertFalse(page.apply_button.isEnabled())
            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())
            with patch('ui.config_page.QFileDialog.getOpenFileName', return_value=(str(seed),'JSON')):
                page.preview()
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertTrue(page.apply_button.isEnabled())
            self.assertIn('Add folder groups', page.report.toPlainText())
            self.assertEqual(context.query('SELECT name FROM folder_group'), [])
            with patch('ui.config_page.QMessageBox.question', return_value=QMessageBox.StandardButton.Yes):
                page.apply_button.click()
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertEqual(context.query('SELECT name FROM folder_group'), [{'name':'Imported'}])
            self.assertFalse(page.apply_button.isEnabled())
            window.close()

    def test_dashboard_force_reclassify_confirms_and_reruns_current_results(self):
        from filecat.__main__ import edit_tag
        from filecat.runner import run_command

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            for name in ('first.txt', 'second.txt'):
                (source/name).write_text('Sample', encoding='utf-8')
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {
                    'folder_groups': [{'name': 'Inputs', 'paths': [{'path': 'inputs'}]}],
                    'classifiers': [
                        dict(name='tags', method='rule', file_types=['txt'], version=1, initial_tagger=True,
                             prompt_or_handler='["docs"]', output_schema={'type': 'array'}),
                        dict(name='details', method='rule', file_types=['txt'], version=1,
                             prompt_or_handler='{}', output_schema={'type': 'object'}),
                    ],
                })
                first = run_command(db, {}, root, 'classify', {})
                self.assertEqual(first['outputs_saved'], 4)
                edit_tag(db, 'add', source/'first.txt', 'manual note')
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            force_button = next(button for button in window.dashboard.findChildren(QPushButton)
                                if button.text() == 'Force Reclassify All')

            def click_dialog(which):
                buttons = app.activeModalWidget().findChild(QDialogButtonBox)
                buttons.button(which).click()

            QTimer.singleShot(0, lambda: click_dialog(QDialogButtonBox.StandardButton.Cancel))
            force_button.click()
            self.assertIsNone(context.commands.worker)
            self.assertEqual(len(context.query('SELECT run_id FROM classification_run')), 1)

            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())
            QTimer.singleShot(0, lambda: click_dialog(QDialogButtonBox.StandardButton.Ok))
            force_button.click()
            self.assertFalse(force_button.isEnabled())
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertTrue(force_button.isEnabled())
            outputs = context.query('SELECT run_id,classifier_name FROM current_classifier_output')
            self.assertEqual(len(outputs), 4)
            self.assertEqual({row['run_id'] for row in outputs}, {first['run_id'] + 1})
            self.assertEqual(context.query("SELECT count(*) AS total FROM file_tag WHERE source='manual'"), [{'total':1}])
            window.close()

    def test_dashboard_classify_button_scans_and_classifies_selected_folder(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            (source/'example.txt').write_text('Sample', encoding='utf-8')
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {
                    'folder_groups': [{'name': 'Inputs', 'paths': [{'path': 'inputs'}]}],
                    'classifiers': [dict(name='tags', method='rule', file_types=['txt'], version=1,
                                         initial_tagger=True, prompt_or_handler='["docs"]',
                                         output_schema={'type': 'array'})],
                })
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())

            next(button for button in window.dashboard.findChildren(QPushButton)
                 if button.text() == 'Process new files').click()
            self.assertIsNotNone(context.commands.worker)
            QTimer.singleShot(5000, loop.quit)
            loop.exec()
            self.assertIsNone(context.commands.worker)
            self.assertIn('1 saved', window.dashboard.live.text())
            self.assertEqual(window.dashboard.activity.item(0, 1).text(), 'example.txt')
            self.assertEqual(window.dashboard.activity.item(0, 3).text(), 'Saved')
            self.assertEqual(context.query('SELECT outputs_saved FROM classification_run'), [{'outputs_saved': 1}])
            window.close()

    def test_rerun_all_updates_only_the_open_file_and_runs_tag_gated_classifiers(self):
        from PIL import Image

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            with Image.new('RGB', (16, 16)) as image:
                for name in ('sample.png', 'other.png'):
                    image.save(source/name)
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {
                    'folder_groups': [{'name': 'Inputs', 'paths': [{'path': 'inputs'}]}],
                    'classifiers': [
                        dict(name='tags', method='rule', file_types=['image'], version=1,
                             initial_tagger=True, prompt_or_handler='["photos"]', output_schema={'type': 'array'}),
                        dict(name='image_description', method='rule', file_types=['image'], version=1,
                             prompt_or_handler='{"description":"Sample"}', output_schema={'type': 'object'}),
                        dict(name='specialist', method='rule', file_types=['image'], version=1, required_tags=['photos'],
                             prompt_or_handler='{}', output_schema={'type': 'object'}),
                    ],
                })
                scan(db, groups(db, []))
                file_id = db.execute("SELECT file_id FROM file WHERE path LIKE '%/sample.png'").fetchone()[0]
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            window.open_issue(file_id)
            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())
            window.detail.rerun_all_button.click()
            self.assertFalse(window.detail.rerun_all_button.isEnabled())
            QTimer.singleShot(6000, loop.quit)
            loop.exec()
            self.assertTrue(window.detail.rerun_all_button.isEnabled())
            self.assertIn('3 updated results saved', window.detail.rerun_status.text())
            outputs = context.query('SELECT file_id,classifier_name FROM current_classifier_output')
            self.assertEqual({(r['file_id'], r['classifier_name']) for r in outputs},
                             {(file_id, name) for name in ('tags', 'image_description', 'specialist')})
            window.close()

    def test_dashboard_local_action_reports_progress_and_completion_across_tabs(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db, db:
                db.executemany('INSERT INTO folder_group(name,enabled,sort_order) VALUES (?,1,0)',
                               [('First group',), ('Second group',)])
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())
            release = Event()
            file_seen = QEventLoop()

            def local_run(db, config, folder, name, parameters, cancel, progress):
                progress({'type': 'run_started', 'run_id': 1})
                event = {'file_id': 7, 'path': str(root/'sample.png'), 'classifier': 'image_description'}
                progress({'type': 'file_started', **event})
                if not release.wait(timeout=5):
                    raise RuntimeError('Test run was not released')
                if name != 'pending' or parameters != {'groups': [1, 2], 'minutes': 15, 'local_only': True}:
                    raise ValueError('Wrong run options')
                progress({'type': 'output_saved', **event})
                return dict(run_id=1, stop_reason='no_work', outputs_saved=2, failures=0)

            context.commands.progress.connect(lambda event: file_seen.quit() if event['type'] == 'file_started' else None)
            with patch('ui.context.run_command', side_effect=local_run):
                window.dashboard.minutes.setValue(15)
                next(button for button in window.dashboard.findChildren(QPushButton)
                     if button.text() == 'Run local providers only').click()
                try:
                    self.assertFalse(window.action_progress.isHidden())
                    self.assertIn('Run local providers only in progress', window.action_status.text())
                    self.assertTrue(window.dashboard.stop_button.isEnabled())
                    QTimer.singleShot(5000, file_seen.quit)
                    file_seen.exec()
                    self.assertRegex(window.dashboard.live.text(), r'Started \d\d:\d\d:\d\d AC[DS]T')
                    self.assertIn('Run 1 · Running', window.dashboard.live.text())
                    self.assertEqual(window.dashboard.activity.item(0, 1).text(), 'sample.png')
                    self.assertEqual(window.dashboard.activity.item(0, 3).text(), 'Running')
                    window.nav.setCurrentRow(4)
                    window.setup.setCurrentIndex(4)
                    self.assertFalse(window.action_progress.isHidden())
                finally:
                    release.set()
                    QTimer.singleShot(6000, loop.quit)
                    loop.exec()
            self.assertTrue(window.action_progress.isHidden())
            self.assertIn('2 saved, 0 failed', window.action_status.text())
            self.assertIn('Run 1 · Finished', window.dashboard.live.text())
            self.assertEqual(window.dashboard.activity.item(0, 3).text(), 'Saved')

            window.settings_page.save()
            QTimer.singleShot(6000, loop.quit)
            loop.exec()
            self.assertIn('Save settings · Completed', window.action_status.text())

            def rejected(db, cancel, emit):
                raise ValueError('Example failure')

            self.assertTrue(context.submit(rejected, label='Validate folders'))
            QTimer.singleShot(6000, loop.quit)
            loop.exec()
            self.assertIn('Validate folders · Example failure', window.action_status.text())
            self.assertTrue(window.action_progress.isHidden())
            window.close()

    def test_file_rerun_shows_progress_and_leaves_navigation_available(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            (source/'sample.txt').write_text('Sample', encoding='utf-8')
            context = Context(root/'test.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {
                    'folder_groups': [{'name': 'Inputs', 'paths': [{'path': 'inputs'}]}],
                    'classifiers': [dict(name='details', method='rule', file_types=['txt'], version=1,
                                         prompt_or_handler='{}', output_schema={'type': 'object'})],
                })
                scan(db, groups(db, []))
            from filecat.backends import Result
            release = Event()

            def slow_classifier(*args, **kwargs):
                if not release.wait(timeout=5):
                    raise RuntimeError('Test classifier was not released')
                return Result({'updated': True}, 'rule')

            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            window.open_issue(1)
            detail = window.detail
            loop = QEventLoop()
            context.commands.busy.connect(lambda active: None if active else loop.quit())
            with patch('filecat.runner.execute', side_effect=slow_classifier):
                detail.rerun_buttons[0].click()
                try:
                    self.assertFalse(detail.rerun_buttons[0].isEnabled())
                    self.assertFalse(detail.rerun_buttons[1].isEnabled())
                    self.assertFalse(detail.rerun_progress.isHidden())
                    self.assertIn('Running details', detail.rerun_status.text())
                    window.nav.setCurrentRow(1)
                    self.assertIs(window.stack.currentWidget(), window.browse)
                    window.open_issue(1)
                    self.assertFalse(detail.rerun_buttons[0].isEnabled())
                finally:
                    release.set()
                    QTimer.singleShot(6000, loop.quit)
                    loop.exec()
            self.assertIsNone(context.commands.worker)
            self.assertTrue(detail.rerun_buttons[0].isEnabled())
            self.assertTrue(detail.rerun_progress.isHidden())
            self.assertIn('Updated result saved', detail.rerun_status.text())
            self.assertEqual(context.query('SELECT output_json FROM current_classifier_output')[0]['output_json'],
                             '{"updated": true}')
            window.close()

    def test_job_editor_saves_runs_and_selects_the_new_job(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root/'inputs'
            source.mkdir()
            (source/'document.txt').write_text('Sample document', encoding='utf-8')
            context = Context(root/'db.sqlite3', {}, root, Commands())
            with context.open() as db:
                configure(db, root/'config.json', {
                    'folder_groups':[{'name':'Inputs','paths':[{'path':'inputs'}]}],
                    'classifiers':[dict(name='tags', method='rule', file_types=['*'], version=1,
                                        initial_tagger=True, prompt_or_handler='["docs"]', output_schema={'type':'array'})],
                })
                scan(db, groups(db, []))
                with db:
                    db.execute("INSERT INTO saved_job VALUES (1,'A prior job','scan','{}',1,'now','now')")
            window = MainWindow(context, QSettings(str(root/'prefs.ini'), QSettings.Format.IniFormat))
            window.nav.setCurrentRow(3)
            jobs = window.jobs
            loop = QEventLoop()
            timer = QTimer(singleShot=True, interval=5000)
            timer.timeout.connect(loop.quit)
            context.commands.busy.connect(lambda active: None if active else loop.quit())

            def fill_dialog():
                dialog = app.activeModalWidget()
                dialog.findChild(QLineEdit).setText('Z classify documents')
                buttons = dialog.findChild(QDialogButtonBox)
                next(button for button in buttons.buttons() if button.text() == 'Save and Run').click()

            QTimer.singleShot(0, fill_dialog)
            jobs.buttons['New_Job'].click()
            timer.start()
            loop.exec()
            self.assertIsNone(context.commands.worker)
            self.assertEqual(jobs.selected()['name'], 'Z classify documents')
            self.assertIn('1 saved, 0 failed', jobs.status.text())
            self.assertEqual(jobs.run_rows[0]['outputs_saved'], 1)

            jobs.buttons['Run_Selected_Job'].click()
            timer.start()
            loop.exec()
            self.assertIsNone(context.commands.worker)
            self.assertIn('0 saved, 0 failed', jobs.status.text())
            self.assertEqual(len(jobs.run_rows), 2)
            window.close()

    def test_rule_draft_runs_without_storing_output(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root/'example.txt'
            path.write_text('sample')
            stat = path.stat()
            context = Context(root/'db.sqlite3',{},root,None)
            with context.open() as db:
                with db:
                    db.execute("""INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at)
                                  VALUES (?,'txt',?,?,'now')""", (str(path),stat.st_size,stat.st_mtime_ns))
                page = Classifiers(context)
                page.name.setText('Draft')
                page.method.setCurrentText('rule')
                page.body.setPlainText('{"topic":"sample"}')
                page.schema.setPlainText('{"type":"object"}')
                commands = []
                def choose_files(parent, title, fields):
                    fields[0][1].setText('1')
                    return True
                with patch('ui.classifiers_page.form_dialog',side_effect=choose_files), \
                     patch.object(page,'task',lambda command, **_: commands.append(command)):
                    page.test()
                result = commands[0](db,Event(),lambda event: None)
                self.assertEqual(result['draft_results'][0]['parsed'],{'topic':'sample'})
                self.assertEqual(db.execute('SELECT count(*) FROM file_classifier_output').fetchone()[0],0)
                self.assertEqual(db.execute('SELECT count(*) FROM classification_run').fetchone()[0],0)
                page.close()

    def test_activating_versions_preserves_earlier_prompts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            context = Context(root/'db.sqlite3',{},root,None)
            with context.open() as db:
                draft = dict(name='example', method='rule', types=['*'], tags=[], initial=False,
                             enabled=True, body='1', schema={'type':'integer'})
                save_version(db,draft,None)
                self.assertIsNone(db.execute('SELECT current_version_id FROM classifier').fetchone()[0])
                activate_version(db,1,1)
                save_version(db,dict(draft,body='2'),1)
                self.assertEqual(db.execute('SELECT current_version_id FROM classifier').fetchone()[0],1)
                activate_version(db,1,2)
                self.assertEqual(db.execute('SELECT current_version_id FROM classifier').fetchone()[0],2)
                self.assertEqual([r[0] for r in db.execute('SELECT prompt_or_handler FROM classifier_version ORDER BY version_no')],
                                 ['1','2'])

    def test_pages_and_preferences(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            context = Context(root/'db.sqlite3',{},root,Commands())
            with context.open() as db:
                seed_providers(db,{})
                with db:
                    db.execute("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES ('missing.png','image',3,4,'now')")
            prefs = QSettings(str(root/'prefs.ini'),QSettings.Format.IniFormat)
            window = MainWindow(context,prefs)
            window.show()
            app.processEvents()
            for index, page in enumerate(window.pages):
                window.nav.setCurrentRow(index)
                self.assertIs(window.stack.currentWidget(),page)
                self.assertEqual(window.last_error.text(),'')
            window.nav.setCurrentRow(1)
            window.show_detail(0)
            self.assertIs(window.stack.currentWidget(),window.detail)
            self.assertIn('missing.png',window.detail.meta.text())
            window.browse.apply({'file_type':'image'})
            window.close()
            second = MainWindow(context,prefs)
            self.assertEqual(second.nav.currentRow(),1)
            self.assertEqual(second.browse.model.filters,{'file_type':'image'})
            self.assertEqual(second.browse.mode,'thumbnails')
            second.close()

