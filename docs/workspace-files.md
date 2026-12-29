# Workspace files

Files live in the workspace tree next to notebooks: Python modules, CSV, JSON, YAML, Markdown, text and small binaries. Databricks calls them workspace files.

## Use them

* **Create**: Workspace > Create > File (an empty text file that opens in the editor), or Create > Upload files.
* **Upload**: the Upload button, Create > Upload files, or drop files on the folder list. Each file gets its own result: uploaded, already there with the same content, or the reason it failed. A name that is taken by a file with other content can be replaced from the upload panel (this needs edit access to that file). Folders are not uploaded: drop the files inside.
* **Edit**: click a file. Text files up to 2 MiB open in an editor with Save (Ctrl+S or Cmd+S). If someone saved the file after you opened it, your save is refused and nothing is overwritten; you can copy your text, load their version, or replace theirs with yours.
* **Other files** (binary, or text over 2 MiB) show their size, type and SHA-256 and a Download button.
* **Rename, move, copy, share, Trash**: the same menus as for notebooks. Trash keeps a file for 30 days.
* **Limits**: 50 MiB per file, 200 files and 200 MiB per upload.

## API

All under `/api/workspace/files`: `GET /limits`, `POST` (create, JSON `parent_id`, `name`, `content`), `POST /upload` (multipart `parent_id`, `overwrite`, `files`), `GET /{id}`, `GET /{id}/text`, `PUT /{id}/text` (`content`, `base_sha256` or `base_updated_at`), `GET /{id}/download`. Rename, move, copy, trash, restore and delete for good use the generic item routes (`/api/workspace/items/file/{id}`). Uploading the same bytes under the same name twice changes nothing.

## Git folders

Every file of a cloned repository is mirrored as a workspace file under the Git folder (notebook files are opened as notebooks instead). Saving or creating a file there writes the working tree, so it shows up as a change to commit and push. A pull, merge, branch switch or discard updates, adds and removes the mirrored files. Rename, move and delete a repository file on the Git folder page.

## Importing from notebooks and jobs

* `sys.path` holds the notebook's own folder and, when the notebook is inside a Git folder, the repository's folder. A file `helpers.py` next to the notebook is `import helpers`.
* The code sees a read-only snapshot of the files the run-as person may read (`app/workspace_files/snapshot.py`: `python_path_folders(principal_id, notebook_id)` names the folders, `build(principal_id, folder_id, dest)` fills a directory). A file the person cannot read is not in it.
* The snapshot is refreshed before every cell, so an edit saved in the editor is there on the next run. A module that was already imported is not reloaded: use `%load_ext autoreload` and `%autoreload 2`, or restart the kernel.
* Files are read-only to code. Write results to the scratch directory of the run, or to a volume with `dbutils.fs`.
* A job Python task has an optional `folder` setting: the workspace folder whose files go on the path of that task.

Check: `cd backend && uv run python scripts/check_workspace_files.py`.
