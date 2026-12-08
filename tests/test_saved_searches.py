import json
import unittest
from contextlib import closing

from filecat.catalog import connect, resolve_tag
from filecat.desktop import browse, merge_tags, save_search


class SearchTests(unittest.TestCase):
    def test_round_trip_and_validation(self):
        with closing(connect(':memory:')) as db:
            filters = {'all_tags':['one','two'],'exclude_tags':['three'],'present':False}
            save_search(db,'Find files',filters,'thumbnails')
            row = db.execute('SELECT * FROM saved_search').fetchone()
            self.assertEqual(json.loads(row['filters_json']),filters)
            self.assertEqual(row['view_mode'],'thumbnails')
            for bad in ({'sql':'DROP TABLE file'},{'present':1},{'all_tags':[4]},{'state':'bad'}):
                with self.assertRaises(ValueError):
                    save_search(db,'Invalid',bad,'table')

    def test_filters_and_merge(self):
        with closing(connect(':memory:')) as db:
            db.executemany("INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at) VALUES (?,'txt',3,4,'now')",
                           [('a.txt',),('b.txt',),('c.txt',)])
            a,b = (resolve_tag(db,name,True) for name in ['one','two'])
            db.executemany("INSERT INTO file_tag VALUES (?,?,'manual','present')",[(1,a),(1,b),(2,a),(3,b)])
            db.execute("INSERT INTO tag_alias VALUES ('uno',?)",(a,))
            self.assertEqual([r['file_id'] for r in browse(db,{'all_tags':['uno','two']})],[1])
            self.assertEqual(len(browse(db,{'any_tags':['one','two']})),3)
            self.assertEqual([r['file_id'] for r in browse(db,{'exclude_tags':['one']})],[3])
            db.execute("UPDATE file_tag SET state='excluded' WHERE file_id=1 AND tag_id=?",(a,))
            db.commit()
            merge_tags(db,a,b)
            self.assertEqual(resolve_tag(db,'uno'),b)
            self.assertEqual(db.execute('SELECT state FROM file_tag WHERE file_id=1').fetchone()[0],'excluded')

    def test_text_state_group_provider_and_date_filters(self):
        from filecat.catalog import configure
        from pathlib import Path
        with closing(connect(':memory:')) as db:
            config = {'folder_groups':[{'name':'Inbox','paths':[{'path':'inbox'}]}],
                      'classifiers':[dict(name='detail',method='rule',file_types=['txt'],version=1,
                                         prompt_or_handler='{}',output_schema={'type':'object'})]}
            configure(db,Path.cwd()/'config.json',config)
            root = db.execute('SELECT root_path FROM folder_group_path').fetchone()[0]
            db.executemany('''INSERT INTO file(path,file_type,size_bytes,modified_at,last_seen_at,is_present,llm_tags_done)
                VALUES (?,'txt',3,?,'now',?,?)''',
                           [(root+'one.txt',10,1,'Y'),(root+'two.txt',20,1,'N'),(root+'gone.txt',30,0,'N')])
            db.execute("""INSERT INTO file_classifier_output VALUES
                       (1,1,1,1,'{"description":"first file","summary":"unique phrase"}','now','ollama','model',NULL)""")
            self.assertEqual([r['file_id'] for r in browse(db,{'text':'unique phrase','provider':'ollama',
                                                              'model':'model','state':'current'})],[1])
            self.assertEqual([r['file_id'] for r in browse(db,{'group':1,'modified_min':15,'modified_max':25})],[2])
            self.assertEqual([r['file_id'] for r in browse(db,{'group':1,'state':'missing'})],[3])
            self.assertEqual([r['file_id'] for r in browse(db,{'state':'pending initial tags'})],[2])
            db.execute("UPDATE file SET llm_tags_done='Y' WHERE file_id=2")
            self.assertEqual([r['file_id'] for r in browse(db,{'state':'partly classified'})],[2])
            db.execute("""INSERT INTO classification_issue
                          (file_id,classifier_id,file_revision,classifier_version_id,issue_type,created_at)
                          VALUES (2,1,1,1,'invalid_output','now')""")
            self.assertEqual([r['file_id'] for r in browse(db,{'state':'review required'})],[2])

