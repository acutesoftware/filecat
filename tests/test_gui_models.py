import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from PySide6.QtWidgets import QApplication

from filecat.desktop import browse
from ui.context import Context
from ui.models import CatalogueModel
from ui.workers import Commands


class ModelTests(unittest.TestCase):
    def test_pagination_sort_and_cache(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            context = Context(root/'db.sqlite3',{},root,Commands())
            path = root/'photo.png'
            with BytesIO() as buffer:
                Image.new('RGB',(80,40),'red').save(buffer, format='PNG')
                thumbnail = buffer.getvalue()
            with context.open() as db, db:
                db.executemany("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES (?,'txt',3,4,'now')",
                               [(f'{i:03}.txt',) for i in range(401)])
                db.execute("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES (?,'image',3,4,'now')",(str(path),))
                db.execute("UPDATE file SET thumbnail=?, thumbnail_revision=file_revision WHERE file_type='image'", (thumbnail,))
                with self.assertRaises(ValueError):
                    browse(db,{},'path DESC;')
            model = CatalogueModel(context)
            model.reset()
            self.assertEqual(model.rowCount(),200)
            model.fetchMore()
            self.assertEqual(model.rowCount(),400)
            self.assertNotIn('thumbnail', model.rows[0])
            model.thumbnails = True
            model.reset({'file_type':'image'})
            self.assertEqual(model.rowCount(),1)
            with patch.object(Path, 'is_file', side_effect=AssertionError('thumbnail paint must not stat files')), \
                 patch.object(Path, 'glob', side_effect=AssertionError('thumbnail paint must not enumerate cache')), \
                 patch.object(context, 'open', side_effect=AssertionError('thumbnail paint must not query SQLite')):
                self.assertFalse(model.thumbnail(model.rows[0]).isNull())
                self.assertIn((402,1), model.pixmaps)
                model.thumbnail(dict(model.rows[0],file_revision=2))
                self.assertIn((402,2), model.pixmaps)
                self.assertFalse(model.thumbnail(dict(model.rows[0], thumbnail=None)).isNull())

