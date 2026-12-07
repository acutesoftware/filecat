import json
import logging
import sqlite3
import subprocess
import time
from pathlib import Path

from jsonschema import Draft202012Validator

from .backends import BackendError, execute
from .catalog import encode, now, refresh_thumbnails, resolve_tag, scan, tag_key, transaction
from .images import ImageSizes


LOG = logging.getLogger(__name__)


class TimeLimit(Exception):
    pass


def batches(db, group_ids, initial, batch_size):
    cursors = dict.fromkeys(group_ids, (0, 0))
    attempted = set()
    while cursors:
        for group_id, cursor in list(cursors.items()):
            jobs = db.execute('''SELECT p.*, v.prompt_or_handler, v.output_schema_json
                FROM pending_classifier p JOIN file_group g USING (file_id)
                JOIN classifier_version v ON v.classifier_version_id = p.current_version_id
                WHERE g.group_id = ? AND p.is_initial_tagger = ?
                  AND (p.file_id, p.classifier_id) > (?, ?)
                ORDER BY p.file_id, p.classifier_id LIMIT ?''',
                (group_id, initial, *cursor, batch_size)).fetchall()
            if len(jobs) < batch_size:
                del cursors[group_id]
            else:
                cursors[group_id] = jobs[-1]['file_id'], jobs[-1]['classifier_id']
            for job in jobs:
                key = job['file_id'], job['classifier_id']
                if key not in attempted:
                    attempted.add(key)
                    yield job


def verify_file(job):
    stat = Path(job['path']).stat()
    if (stat.st_size, stat.st_mtime_ns) != (job['size_bytes'], job['modified_at']):
        raise ValueError('File changed since it was scanned')


def save(db, job, result, run_id):
    Draft202012Validator(json.loads(job['output_schema_json'])).validate(result.value)
    output = encode(result.value)
    initial = job['is_initial_tagger']
    if initial:
        tags = result.value.get('tags') if isinstance(result.value, dict) else result.value
        if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
            raise ValueError('Initial tagger must return a list of tag names or an object with a tags list')
        if isinstance(result.value, dict) and 'category' in result.value:
            category = result.value['category']
            if not isinstance(category, str):
                raise ValueError('Initial tagger category must be a tag name')
            tags = [category, *tags]
        for tag in tags:
            tag_key(tag)
    with transaction(db):
        verify_file(job)
        pending = db.execute('''SELECT 1 FROM pending_classifier WHERE file_id = ? AND classifier_id = ?
            AND file_revision = ? AND current_version_id = ? AND is_initial_tagger = ?''',
            (job['file_id'], job['classifier_id'], job['file_revision'], job['current_version_id'], initial)).fetchone()
        if not pending:
            db.execute('UPDATE classification_run SET reported_tokens = reported_tokens + ? WHERE run_id = ?',
                       (result.tokens, run_id))
            return
        if initial:
            db.execute("DELETE FROM file_tag WHERE file_id = ? AND source = 'llm'", (job['file_id'],))
            tag_ids = {resolve_tag(db, tag, create=True) for tag in tags}
            db.executemany("INSERT INTO file_tag VALUES (?, ?, 'llm', 'present')",
                           ((job['file_id'], tag_id) for tag_id in tag_ids))
            db.execute("UPDATE file SET llm_tags_done = 'Y' WHERE file_id = ?", (job['file_id'],))
        db.execute('''INSERT INTO file_classifier_output VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (file_id, classifier_id) DO UPDATE SET
              file_revision = excluded.file_revision, classifier_version_id = excluded.classifier_version_id,
              output_json = excluded.output_json, completed_at = excluded.completed_at,
              backend = excluded.backend, model = excluded.model, run_id = excluded.run_id''',
            (job['file_id'], job['classifier_id'], job['file_revision'], job['current_version_id'],
             output, now(), result.backend, result.model, run_id))
        db.execute('''UPDATE classification_run SET outputs_saved = outputs_saved + 1,
            reported_tokens = reported_tokens + ? WHERE run_id = ?''', (result.tokens, run_id))


def run(db, group_ids, seconds, attempt_timeout, batch_size, scan_first=True, output_dir=None, llm=None,
        reclassify=False, images=ImageSizes()):
    deadline = time.perf_counter() + seconds

    def remaining():
        left = deadline - time.perf_counter()
        if left <= 0:
            raise TimeLimit()
        return left

    with db:
        run_id = db.execute('INSERT INTO classification_run (started_at) VALUES (?)', (now(),)).lastrowid
    if group_ids:
        start = (run_id - 1) % len(group_ids)
        group_ids = group_ids[start:] + group_ids[:start]
    reason = 'error'
    files_requeued = 0
    try:
        if scan_first:
            scan(db, group_ids, remaining, output_dir, thumbnail_size=images.thumbnail)
        else:
            refresh_thumbnails(db, group_ids, images.thumbnail, remaining)
        if reclassify:
            remaining()
            with transaction(db):
                files_requeued = db.execute('''UPDATE file SET llm_tags_done = 'N'
                    WHERE llm_tags_done = 'Y' AND file_id IN (
                        SELECT e.file_id FROM eligible_classifier e
                        JOIN file_group g USING (file_id)
                        WHERE e.is_initial_tagger = 1 AND g.group_id IN (SELECT value FROM json_each(?))
                    )''', (json.dumps(group_ids),)).rowcount
        reason = classify(db, run_id, group_ids, remaining, attempt_timeout, batch_size, output_dir, llm, images)
    except TimeLimit:
        reason = 'time_limit'
    except KeyboardInterrupt:
        reason = 'interrupted'
        raise
    finally:
        with db:
            db.execute('UPDATE classification_run SET finished_at = ?, stop_reason = ? WHERE run_id = ?',
                       (now(), reason, run_id))
    summary = dict(db.execute('SELECT * FROM classification_run WHERE run_id = ?', (run_id,)).fetchone())
    if reclassify:
        summary['files_requeued'] = files_requeued
    return summary


def classify(db, run_id, group_ids, remaining, attempt_timeout, batch_size, output_dir, llm, images):
    for initial in (True, False):
        remaining()
        for job in batches(db, group_ids, initial, batch_size):
            timeout = min(attempt_timeout, remaining())
            result = None
            try:
                verify_file(job)
                if (llm and llm.backend == 'ollama' and not llm.vision and job['method'] == 'llm'
                        and job['file_type'] == 'image' and job['name'] in ('image_description', 'HAS_TEXT')):
                    continue
                image_size = images.describe if job['name'] == 'image_description' else images.initial
                result = execute(job, timeout, output_dir=output_dir, llm=llm, image_size=image_size)
                save(db, job, result, run_id)
            except sqlite3.Error:
                raise
            except Exception as exc:
                LOG.warning('%s failed for %s: %s', job['name'], job['path'], exc)
                tokens = result.tokens if result else getattr(exc, 'tokens', 0)
                with db:
                    db.execute('''UPDATE classification_run SET failures = failures + 1,
                        reported_tokens = reported_tokens + ? WHERE run_id = ?''', (tokens, run_id))
                if isinstance(exc, BackendError) and exc.usage_limit:
                    return 'codex_limit'
                if isinstance(exc, subprocess.TimeoutExpired):
                    remaining()
    remaining()
    return 'no_work'
