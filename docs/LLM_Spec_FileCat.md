# LLM_Spec_FileCat

## Use `llm_tags_done` on the file row to decide **which files need their first tagging pass**, then use the **classifier output itself** to decide which specialist work is done. SQLite would hold one current output per file and classifier, plus one summary row per nightly run. There’s no need for a separate job or attempt record for every file.

## Proposed SQLite tables

### Files and folder groups

| Table | Columns | Purpose |
|---|---|---|
| `file` | `file_id` PK, `path` UNIQUE, `file_type`, `size_bytes`, `modified_at`, `file_revision`, `llm_tags_done` default `N`, `last_seen_at`, `is_present` | The FileCat inventory. Increment `file_revision` and reset `llm_tags_done` to `N` when the file changes. |
| `folder_group` | `group_id` PK, `name` UNIQUE, `enabled`, `sort_order` | Groups such as **Family photos**, **Food photos**, or **Game screenshots**. |
| `folder_group_path` | `group_id` FK, `root_path`, `recursive` | One or more starting folders per group. A file can match more than one group and still have a single inventory row. |

### Tags

| Table | Columns | Purpose |
|---|---|---|
| `tag` | `tag_id` PK, `tag_key` UNIQUE, `display_name` | One row per canonical tag, such as `hamburger` or `world of warcraft`. |
| `tag_alias` | `alias_key` PK, `tag_id` FK | Maps alternate names to a tag, such as `wow` to `world of warcraft`. |
| `file_tag` | `file_id` FK, `tag_id` FK, `source` (`llm` or `manual`), `state` (`present` or `excluded`) | Links files to tags. Unique on `(file_id, tag_id, source)`. A manual assignment or exclusion takes precedence over an LLM tag. |

Python normalises each tag name returned by the model, checks the alias table, and inserts the canonical tag if it’s new. Seed the tags that drive specialist classifiers when you configure those classifiers. Descriptive tags such as `sunny` can be created as FileCat encounters them.

### Classifier definitions and outputs

| Table | Columns | Purpose |
|---|---|---|
| `classifier` | `classifier_id` PK, `name` UNIQUE, `method` (`llm`, `python`, or `rule`), `enabled`, `current_version_id` FK | Stable definitions such as `image_tags`, `hamburger_ingredients`, and `wow_screenshot_details`. |
| `classifier_version` | `classifier_version_id` PK, `classifier_id` FK, `version_no`, `prompt_or_handler`, `output_schema_json` | The exact prompt or code handler and its expected output. Editing a prompt creates a new version. |
| `file_type_classifier` | `file_type`, `classifier_id` FK, `is_initial_tagger` | Maps file types to classifiers. Allow at most one initial tagger per file type so `llm_tags_done` has a clear meaning. |
| `classifier_required_tag` | `classifier_id` FK, `tag_id` FK | A classifier with required tags runs only when **all** are present. `wow_screenshot_details` would have two rows, one for `screenshot` and one for `world of warcraft`. |
| `file_classifier_output` | `file_id` FK, `classifier_id` FK, `file_revision`, `classifier_version_id` FK, `output_json`, `completed_at`, `backend`, `model`, `run_id` FK nullable | The latest successful output, keyed by `(file_id, classifier_id)`. A matching file revision and classifier version means the work is done. |

An empty tag list or a valid result of `unknown` still counts as a successful output. A timeout or invalid response leaves the file eligible to try again. For a tagging failure, `llm_tags_done` stays `N`.

### Nightly run summary

| Table | Columns | Purpose |
|---|---|---|
| `classification_run` | `run_id` PK, `started_at`, `finished_at`, `stop_reason`, `outputs_saved`, `failures`, `reported_tokens` | One row per invocation. Typical stop reasons are `no_work`, `time_limit`, and `codex_limit`. |

The output’s `run_id` tells you which nightly run produced it. The run row gives you the totals for that night, including failures. Individual failed attempts can go in the ordinary application log if you need to diagnose them.

## How the processes run

1. **Scan the selected folder groups.** Update `file` with newly found files and changes. A new file starts with `llm_tags_done = 'N'`. If the file changes, increment its revision and reset the flag. When you activate a new initial-tagging prompt, reset the flag for the file types that use it. While the flag is `N`, older automatic tags don’t count for current searches or specialist eligibility. Manual tags still apply.

2. **Get the initial list of tag names.** Select files with `llm_tags_done = 'N'` and an enabled initial tagger. For each successful response, update `tag`, replace that file’s LLM rows in `file_tag`, save the tagger’s output, and set `llm_tags_done = 'Y'` **in one transaction**. This also handles a file whose correct tag list is empty.

3. **Run the remaining classifiers.** Find files whose type and current tags match each classifier’s rules. Run it if its output is missing, belongs to an earlier file revision, or came from an earlier classifier version. Upsert the successful output. Adding `hamburger_ingredients` next month will automatically pick up the existing files tagged `hamburger`. If you remove a required tag, the old output can stay in SQLite while the current LifePIM view omits it.

4. **Stop at the nightly limit.** Rotate through the enabled folder groups in small batches and save each result as it finishes. After an hour, or when Codex reports a usage limit, finish the `classification_run` row. Tomorrow’s run uses the same queries. The `N` flags identify unfinished tagging, and missing or outdated outputs identify everything else.