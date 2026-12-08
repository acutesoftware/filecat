import os
os.environ['QT_QPA_PLATFORM'] = 'offscreen'

import tempfile
import unittest
from pathlib import Path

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
            Image.new('RGB',(80,40),'red').save(path)
            with context.open() as db, db:
                db.executemany("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES (?,'txt',3,4,'now')",
                               [(f'{i:03}.txt',) for i in range(401)])
                db.execute("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES (?,'image',3,4,'now')",(str(path),))
                with self.assertRaises(ValueError):
                    browse(db,{},'path DESC;')
            model = CatalogueModel(context)
            model.reset()
            self.assertEqual(model.rowCount(),200)
            model.fetchMore()
            self.assertEqual(model.rowCount(),400)
            model.reset({'file_type':'image'})
            self.assertEqual(model.rowCount(),1)
            model.cache,model.cache_limit = root/'cache',32768
            self.assertFalse(model.thumbnail(model.rows[0]).isNull())
            self.assertTrue((model.cache/'402-1.png').exists())
            model.thumbnail(dict(model.rows[0],file_revision=2))
            self.assertTrue((model.cache/'402-2.png').exists())
            path.unlink()
            model.thumbnail(model.rows[0])

