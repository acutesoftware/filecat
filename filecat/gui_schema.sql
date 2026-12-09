CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS llm_provider (
    provider_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, profile_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1))
);
CREATE TABLE IF NOT EXISTS folder_group_route (
    group_id INTEGER PRIMARY KEY REFERENCES folder_group,
    local_only INTEGER NOT NULL CHECK(local_only IN (0,1)),
    provider_id INTEGER REFERENCES llm_provider
);
CREATE TABLE IF NOT EXISTS folder_route (
    group_id INTEGER NOT NULL, root_path TEXT NOT NULL, local_only INTEGER NOT NULL CHECK(local_only IN (0,1)),
    provider_id INTEGER REFERENCES llm_provider,
    PRIMARY KEY(group_id, root_path),
    FOREIGN KEY(group_id, root_path) REFERENCES folder_group_path ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS saved_search (
    saved_search_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, filters_json TEXT NOT NULL,
    view_mode TEXT NOT NULL DEFAULT 'table' CHECK(view_mode IN ('table','thumbnails')),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS saved_job (
    saved_job_id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, command_name TEXT NOT NULL,
    parameters_json TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0,1)),
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS classification_issue (
    issue_id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES file,
    classifier_id INTEGER NOT NULL REFERENCES classifier, file_revision INTEGER NOT NULL,
    classifier_version_id INTEGER NOT NULL REFERENCES classifier_version,
    provider_id INTEGER REFERENCES llm_provider,
    issue_type TEXT NOT NULL CHECK(issue_type IN ('refused','invalid_output','provider_error','blocked')),
    message TEXT, created_at TEXT NOT NULL, resolved_at TEXT, run_id INTEGER REFERENCES classification_run
);
CREATE UNIQUE INDEX IF NOT EXISTS issue_identity ON classification_issue
    (file_id,classifier_id,file_revision,classifier_version_id,ifnull(provider_id,0),issue_type);
CREATE VIEW IF NOT EXISTS current_issue AS
SELECT i.* FROM classification_issue i JOIN file f USING(file_id) JOIN classifier c USING(classifier_id)
WHERE i.resolved_at IS NULL AND f.is_present AND c.enabled
  AND f.file_revision=i.file_revision AND c.current_version_id=i.classifier_version_id;
CREATE TABLE IF NOT EXISTS run_provider_total (
    run_id INTEGER NOT NULL REFERENCES classification_run,
    backend TEXT NOT NULL, model TEXT NOT NULL, outputs INTEGER NOT NULL, tokens INTEGER NOT NULL,
    PRIMARY KEY(run_id, backend, model)
);

