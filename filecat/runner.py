import json
import logging
import sqlite3
import subprocess
import time
from pathlib import Path

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from .backends import BackendError, execute
from .catalog import asset_folder, cleanup_orphan_previews, encode, now, refresh_image_assets, resolve_tag, scan, tag_key, transaction
from .images import ImageSizes, stored_preview
from .desktop import Blocked, effective_config, router
from .processing import processing_lock


LOG = logging.getLogger(__name__)


class TimeLimit(Exception):
    pass


class Cancelled(Exception):
    pass


def run_command(db, config, folder, name, parameters, cancel=None, progress=lambda event: None, *, exclude_output_dir=None):
    from .images import image_sizes

    enabled = [row[0] for row in db.execute(
        'SELECT group_id FROM folder_group WHERE enabled ORDER BY sort_order,group_id')]
    group_ids = parameters.get('groups') or enabled
    if set(group_ids) - set(enabled):
        raise ValueError('The job refers to a missing or disabled folder group')
    images = image_sizes(effective_config(db, config))

    def check():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    if name in ('scan', 'refresh'):
        with processing_lock(folder):
            return {'file_observations': scan(db, group_ids, check, folder, progress=progress, sizes=images,
                                              exclude_output_dir=exclude_output_dir)}
    if name == 'previews':
        with processing_lock(folder):
            tally = refresh_image_assets(db, group_ids, images, check, folder, progress,
                                         retry_failed=parameters.get('retry_failed', False), file_id=parameters.get('file'))
            if parameters.get('clean_orphans'):
                tally['orphan_previews_removed'] = cleanup_orphan_previews(db, folder, check)
            return tally
    if name not in ('pending', 'classify', 'review', 'classifier', 'reclassify'):
        raise ValueError('Unknown job command')
    target = (parameters.get('file'), parameters.get('classifier'))
    minutes = parameters.get('minutes', 60)
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        raise ValueError('Run duration must be 1 to 1440 minutes')
    return run(db, group_ids, minutes*60, 180, 5, scan_first=name == 'classify',
               output_dir=folder, images=images, cancel=cancel, progress=progress,
               route=router(db, config, parameters.get('provider'), parameters.get('local_only', False)),
               target=target if name == 'reclassify' or any(target) else None, review=name == 'review',
               exclude_output_dir=exclude_output_dir)


def batches(db, group_ids, batch_size, target=None, review=False):
    """Refresh eligibility after initial tags and after the image text check."""
    cursors = dict.fromkeys(group_ids, 0)
    visited = set()
    source = 'eligible_classifier' if target or review else 'pending_classifier'
    target_file, classifier = target or (None, None)
    scope = '''(? IS NULL OR p.classifier_id = ?)
        AND (NOT ? OR EXISTS(SELECT 1 FROM current_issue i WHERE i.file_id=p.file_id
                            AND i.classifier_id=p.classifier_id))'''
    args = (classifier, classifier, review)
    while cursors:
        for group_id, cursor in list(cursors.items()):
            files = db.execute(f'''SELECT DISTINCT p.file_id
                FROM {source} p JOIN file_group g USING (file_id)
                WHERE g.group_id=? AND p.file_id>? AND (? IS NULL OR p.file_id=?) AND {scope}
                ORDER BY p.file_id LIMIT ?''',
                (group_id, cursor, target_file, target_file, *args, batch_size)).fetchall()
            if len(files) < batch_size:
                del cursors[group_id]
            else:
                cursors[group_id] = files[-1]['file_id']
            for (file_id,) in files:
                if file_id in visited:
                    continue
                visited.add(file_id)
                for initial, transcription in ((True, False), (False, False), (False, True)):
                    jobs = db.execute(f'''SELECT p.*, v.prompt_or_handler, v.output_schema_json,
                        f.llm_preview_path,f.llm_preview_width,f.llm_preview_height,
                        f.llm_preview_revision,f.preview_error_revision,
                        (SELECT root_path FROM folder_group_path root WHERE root.group_id=?
                         AND substr(p.path,1,length(root.root_path))=root.root_path
                         AND (root.recursive OR instr(substr(p.path,length(root.root_path)+1),'/')=0)
                         ORDER BY length(root.root_path) DESC LIMIT 1) AS root
                        FROM {source} p JOIN file f USING(file_id)
                        JOIN classifier_version v ON v.classifier_version_id=p.current_version_id
                        WHERE p.file_id=? AND p.is_initial_tagger=? AND (p.name='gettext')=? AND {scope}
                        ORDER BY (p.name='image_description') DESC, p.classifier_id''',
                        (group_id, file_id, initial, transcription, *args)).fetchall()
                    yield from jobs


def verify_file(job):
    stat = Path(job['path']).stat()
    if (stat.st_size, stat.st_mtime_ns) != (job['size_bytes'], job['modified_at']):
        raise Blocked('Original file changed since it was scanned. Scan the folder again.')


def save(db, job, result, run_id, force=False):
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
        source = 'eligible_classifier' if force else 'pending_classifier'
        pending = db.execute(f'''SELECT 1 FROM {source} WHERE file_id = ? AND classifier_id = ?
            AND file_revision = ? AND current_version_id = ? AND is_initial_tagger = ?''',
            (job['file_id'], job['classifier_id'], job['file_revision'], job['current_version_id'], initial)).fetchone()
        if not pending:
            db.execute('UPDATE classification_run SET reported_tokens = reported_tokens + ? WHERE run_id = ?',
                       (result.tokens, run_id))
            return False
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
        db.execute('''INSERT INTO run_provider_total VALUES (?,?,?,1,?)
            ON CONFLICT(run_id,backend,model) DO UPDATE SET outputs=outputs+1,tokens=tokens+excluded.tokens''',
                   (run_id, result.backend, result.model or '', result.tokens))
        db.execute('UPDATE classification_issue SET resolved_at=? WHERE file_id=? AND classifier_id=?',
                   (now(), job['file_id'], job['classifier_id']))
    return True


def run(db, group_ids, seconds, attempt_timeout, batch_size, scan_first=True, output_dir=None, llm=None,
        reclassify=False, images=ImageSizes(), cancel=None, progress=lambda event: None,
        route=None, target=None, review=False, exclude_output_dir=None):
    with processing_lock(asset_folder(db, output_dir)):
        if route is None and db.execute('SELECT 1 FROM folder_route UNION ALL SELECT 1 FROM folder_group_route LIMIT 1').fetchone():
            route = router(db, {})
        return run_locked(db, group_ids, seconds, attempt_timeout, batch_size, scan_first, output_dir,
                          llm, reclassify, images, cancel, progress, route, target, review, exclude_output_dir)


def run_locked(db, group_ids, seconds, attempt_timeout, batch_size, scan_first, output_dir, llm,
               reclassify, images, cancel, progress, route, target, review, exclude_output_dir):
    deadline = time.perf_counter() + seconds

    def remaining():
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        left = deadline - time.perf_counter()
        if left <= 0:
            raise TimeLimit()
        return left

    with db:
        started_at = now()
        run_id = db.execute('INSERT INTO classification_run (started_at) VALUES (?)', (started_at,)).lastrowid
    progress({'type': 'run_started', 'run_id': run_id, 'started_at': started_at})
    if group_ids:
        start = (run_id - 1) % len(group_ids)
        group_ids = group_ids[start:] + group_ids[:start]
    reason = 'error'
    files_requeued = 0
    try:
        if scan_first:
            scan(db, group_ids, remaining, output_dir, progress=progress, sizes=images,
                 exclude_output_dir=exclude_output_dir)
        if reclassify:
            remaining()
            with transaction(db):
                files_requeued = db.execute('''UPDATE file SET llm_tags_done = 'N'
                    WHERE llm_tags_done = 'Y' AND file_id IN (
                        SELECT e.file_id FROM eligible_classifier e
                        JOIN file_group g USING (file_id)
                        WHERE e.is_initial_tagger = 1 AND g.group_id IN (SELECT value FROM json_each(?))
                    )''', (json.dumps(group_ids),)).rowcount
        reason = classify(db, run_id, group_ids, remaining, attempt_timeout, batch_size, output_dir, llm, images,
                          progress, route, target, review)
    except TimeLimit:
        reason = 'time_limit'
    except Cancelled:
        reason = 'cancelled'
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
    progress({'type': 'run_finished', **summary})
    return summary


def classify(db, run_id, group_ids, remaining, attempt_timeout, batch_size, output_dir, llm, images,
             progress, route, target, review):
    preview_folder = asset_folder(db, output_dir)
    remaining()
    for job in batches(db, group_ids, batch_size, target, review):
        timeout = min(attempt_timeout, remaining())
        result = None
        provider_id = None
        selected = llm
        event = {'file_id': job['file_id'], 'classifier': job['name'], 'path': job['path'],
                 'root': job['root'], 'run_id': run_id}
        try:
            verify_file(job)
            if route:
                provider_id, selected = route(job)
                if provider_id is not None:
                    event['provider'] = route.providers[provider_id][0]
            if (selected and selected.backend == 'ollama' and not selected.vision and job['method'] == 'llm'
                    and job['file_type'] == 'image' and job['name'] in ('image_description', 'HAS_TEXT', 'gettext')):
                continue
            if not target and not review and db.execute('''SELECT 1 FROM classification_issue
                WHERE file_id=? AND classifier_id=? AND file_revision=? AND classifier_version_id=?
                AND provider_id IS ? AND issue_type IN ('refused','invalid_output')''',
                (job['file_id'], job['classifier_id'], job['file_revision'], job['current_version_id'],
                 provider_id)).fetchone():
                continue
            if job['method'] == 'llm' and job['file_type'] == 'image':
                check_image_preview(dict(job), preview_folder, images.initial)
            progress({'type': 'file_started', **event})
            work_folder = preview_folder if job['method'] == 'llm' and job['file_type'] == 'image' else output_dir
            result = execute(dict(job, check_time=remaining), timeout, output_dir=work_folder, llm=selected)
            if save(db, job, result, run_id, bool(target or review)):
                progress({'type': 'output_saved', **event})
            else:
                progress({'type': 'file_skipped', **event})
        except (sqlite3.Error, Cancelled, TimeLimit):
            raise
        except Exception as exc:
            kind = ('blocked' if isinstance(exc, Blocked) else 'invalid_output'
                    if isinstance(exc, (ValidationError, ValueError)) else
                    getattr(exc, 'issue_type', 'provider_error'))
            message = safe_issue_message(exc)
            LOG.warning('FileCat issue: %s failed for %s: %s', job['name'], job['path'], message)
            tokens = result.tokens if result else getattr(exc, 'tokens', 0)
            with db:
                db.execute('''INSERT INTO classification_issue(file_id,classifier_id,file_revision,
                    classifier_version_id,provider_id,issue_type,message,created_at,run_id)
                    VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET message=excluded.message,
                    created_at=excluded.created_at,resolved_at=NULL,run_id=excluded.run_id''',
                    (job['file_id'], job['classifier_id'], job['file_revision'], job['current_version_id'],
                     provider_id, kind, message, now(), run_id))
                db.execute('''UPDATE classification_run SET failures = failures + 1,
                    reported_tokens = reported_tokens + ? WHERE run_id = ?''', (tokens, run_id))
            progress({'type': 'warning', 'message': message, **event})
            if isinstance(exc, BackendError) and exc.usage_limit:
                return 'codex_limit'
            if isinstance(exc, subprocess.TimeoutExpired):
                remaining()
    remaining()
    return 'no_work'


def check_image_preview(job, folder, bounds):
    try:
        if stored_preview(job, folder, bounds).is_file():
            return
    except (OSError, ValueError):
        pass
    if job.get('preview_error_revision') == job['file_revision']:
        raise Blocked('Image preview generation failed. Use Retry image preview.')
    raise Blocked('Image preview is unavailable for this file revision. Scan or rebuild previews.')


def safe_issue_message(exc):
    """Use known-safe summaries only. Never interpolate raw provider or validation output."""
    if isinstance(exc, Blocked):
        message = str(exc)
    elif isinstance(exc, subprocess.TimeoutExpired):
        message = f'Provider timed out after {exc.timeout:g} seconds'
    elif isinstance(exc, BackendError) and exc.usage_limit:
        message = 'Codex usage limit reached'
    elif isinstance(exc, BackendError) and exc.safe_detail:
        message = exc.safe_detail
    elif isinstance(exc, BackendError) and exc.issue_type == 'refused':
        message = 'Provider refused the request'
    elif isinstance(exc, (ValidationError, ValueError)) or (
            isinstance(exc, BackendError) and exc.issue_type == 'invalid_output'):
        message = 'Provider returned invalid structured output'
    elif isinstance(exc, FileNotFoundError):
        message = 'Original file is missing. Scan the folder again.'
    else:
        message = f'Classification failed ({type(exc).__name__})'
    return ' '.join(''.join(char if char.isprintable() else ' ' for char in message).split())[:500]
