# Notebooks and Python code

A notebook mixes Python, SQL and markdown cells. Each person gets a private Python process per notebook, and jobs run their Python and notebook tasks in the same kind of process. This page lists what your Python code can use to reach data, how that is checked, and what changed now that code runs inside a sandbox.

## What a cell can use

| You want | Use |
|---|---|
| Rows of a query as a DataFrame | `sql("select * from main.sales.orders")` |
| Rows of a table as a DataFrame | `table("main.sales.orders")` |
| List, copy, move or remove files in a volume | `dbutils.fs.ls`, `cp`, `mv`, `rm`, `mkdirs` |
| The bytes of a volume file | `read_volume("/Volumes/main/sales/docs/a.csv")` |
| Write bytes to a volume file | `write_volume("/Volumes/main/sales/docs/a.csv", data)` |
| A file object for pandas and other libraries | `open_volume(path, mode)` |
| A secret | `secrets.get("env/name")` or `dbutils.secrets.get("env", "name")` |
| Run another notebook | `dbutils.notebook.run(path, timeout_seconds, arguments)` |

Everything above runs as the person who ran the cell. For a job, that is the person the run acts as. You can only reach what that person may reach in the [Catalog](/help/catalog): `SELECT` on a table, `READ VOLUME` to read a volume's files, `WRITE VOLUME` to change them. Column masks and row filters apply to `sql()` and `table()` in the same way.

## What changed for Python users

Code runs in a sandbox on the server. It can no longer open the files the platform keeps on disk: the warehouse database, the Delta and Parquet files of tables, and the folders that hold volume files. The platform's own settings, keys and other people's work are out of reach for the same reason. Reading data now goes through the API, where your grants are checked.

On a server where the sandbox cannot be used and an administrator allowed best-effort mode (see the [Security guide](/help/security-guide)), the old direct reads may still happen to work. Do not rely on that: write new code with the helpers below, which work in both modes and are checked against your grants.

What stops working:

* `duckdb.connect()` on the warehouse file, and DuckDB, Polars, PyArrow or pandas reading a path under the platform's data directory.
* `os.listdir`, `glob`, `open` and `pd.read_csv` on the folder a volume is stored in, or on a `/Volumes/...` path. There is no mounted file system behind `/Volumes`, so these fail with "No such file or directory".
* Writing files into a volume's folder with `df.to_csv(path)` or `shutil.copy`.

What works instead:

| Before | After |
|---|---|
| `con = duckdb.connect("/srv/lakehouse/data/warehouse.duckdb", read_only=True)`<br>`df = con.sql("select * from main.sales.orders").df()` | `df = table("main.sales.orders")`<br>or `df = sql("select * from main.sales.orders where region = 'EU'")` |
| `pd.read_parquet("/srv/.../volumes/main/sales/docs/x.parquet")` | `pd.read_parquet(open_volume("/Volumes/main/sales/docs/x.parquet", "rb"))` |
| `pd.read_csv("/Volumes/main/sales/docs/a.csv")` | `pd.read_csv(open_volume("/Volumes/main/sales/docs/a.csv"))` |
| `os.listdir(volume_folder)` | `[f.name for f in dbutils.fs.ls("/Volumes/main/sales/docs/")]` |
| `df.to_csv(volume_folder + "/out.csv")` | `with open_volume("/Volumes/main/sales/docs/out.csv", "w") as f:`<br>`    df.to_csv(f, index=False)` |
| `shutil.copy(local_file, volume_folder)` | `dbutils.fs.cp("file:/tmp/report.pdf", "/Volumes/main/sales/docs/")` |
| `open(volume_folder + "/note.txt").read()` | `read_volume("/Volumes/main/sales/docs/note.txt").decode()` |

Your notebook's own scratch folder and `/tmp` still work as before for temporary files. Use them for anything you do not need to keep, and `dbutils.fs.cp` to move the result into a volume.

If you do reach for a `/Volumes/...` path in plain Python, the error tells you what to use instead: a line is added under the usual message that names `open_volume()` and `read_volume()`. Nothing is hidden behind the scenes, so `open()` itself behaves as in any Python.

`duckdb` and `pd` are still in the cell's namespace. DuckDB works on DataFrames in memory (`duckdb.sql("select * from df")`) and on files in your scratch folder. It cannot see the warehouse.

## Volume paths

A volume file is named `/Volumes/<catalog>/<schema>/<volume>/<path>`. A `dbfs:` prefix is accepted. A path that contains `..`, backslashes or control characters is refused, a link inside a volume is never followed, and a path outside `/Volumes` is not a volume path.

## dbutils.fs

The commands follow the Databricks utility. Python uses `snake_case` for keywords, and `from` is a Python keyword, so give the first two arguments by position.

| Command | What it does |
|---|---|
| `dbutils.fs.ls(dir)` | Lists a folder. Each entry has `path`, `name` (a folder's ends with `/`), `size` and `modificationTime` in milliseconds. A file lists as itself. |
| `dbutils.fs.head(file, max_bytes=65536)` | The first bytes as text. Prints a note when the file is longer. |
| `dbutils.fs.put(file, contents, overwrite=False)` | Writes text as UTF-8. Raises `FileExistsError` when a different file is there and `overwrite` is off. |
| `dbutils.fs.cp(from, to, recurse=False)` | Copies a file, or a folder with `recurse=True`. A destination that is a folder, or ends in `/`, receives the source under its own name. An existing file is replaced. Either side may be a local path such as `file:/tmp/x`. |
| `dbutils.fs.mv(from, to, recurse=False)` | A copy followed by a delete, as in Databricks. |
| `dbutils.fs.rm(dir, recurse=False)` | Removes a file or folder. A folder with content needs `recurse=True`. Returns `False` when the path is not there. |
| `dbutils.fs.mkdirs(dir)` | Creates a folder and its parents. Safe to repeat. |

`dbutils.fs.mount`, `mounts`, `unmount`, `refreshMounts` and `updateMount` raise an error that says this workspace has no mounts. `%fs` is not supported in a cell; call `dbutils.fs` from a Python cell.

## open_volume, read_volume and write_volume

`open_volume(path, mode="r", encoding="utf-8")` returns a file object that every library accepts. The modes are `r`, `rb`, `w`, `wb`, `a`, `ab`, `x` and `xb`. The file is read whole when it is opened and written whole when it is closed, so close it or use `with`. If the `with` block raises, nothing is written. `w` replaces an existing file, `x` fails when one exists and `a` appends.

`write_volume(path, data, overwrite=False)` is the same for bytes. Writing a file that already holds exactly the same bytes changes nothing and succeeds, so a retry is safe. Different bytes need `overwrite=True`. Missing folders are created.

A file moved through these helpers is held in memory, so it can be at most 64 MiB. Larger data belongs in a table: load it with a SQL statement or the ingestion page, then read it with `sql()` or `table()`.

## table

`table(name, limit=100000, columns=None)` returns a DataFrame. `name` can be `catalog.schema.table`, `schema.table` or `table`. Up to 100,000 rows come back, and `df.attrs["truncated"]` is `True` when there were more. It runs the same governed path as `sql()`: your `SELECT` grant is needed, masks and row filters apply, and the statement is recorded in query history with the source `Notebook table()`.

## Who can do what

The same privileges as in the Catalog decide every call, in the same order, so the answers match what you see there:

| Action | Needs |
|---|---|
| List, read, stat, `head`, `cp` from a volume | `READ VOLUME` on the volume (or its schema or catalog) |
| `put`, `write_volume`, `cp` or `mv` into a volume, `mkdirs`, `rm` | `WRITE VOLUME` |
| `table()` | `SELECT` on the table, and the `sql.execute` permission |

A person without the privilege gets `PermissionError` with the same sentence the Catalog shows. A path that does not exist gets `FileNotFoundError`. Writes and deletes appear in the volume's history and in the audit log under the person's name.

An API token that started the cell keeps its scopes. Reading volumes through code needs `catalog.read` and `sql.read`, changing them needs `catalog.write`, and `table()` needs `sql.read`. An environment that is read-only still allows the reads and refuses the writes.

## Errors you may see

| You see | Meaning |
|---|---|
| `FileNotFoundError: ... No such file or directory: '/Volumes/...'` followed by a line about `open_volume()` | Plain Python was given a volume path. Use `open_volume()` or `read_volume()`. |
| `PermissionError: Blocked by table access: you need READ VOLUME on volume ...` | Ask the volume's owner for the privilege. |
| `FileExistsError: ... already exists; pass overwrite=True to replace it` | A different file is already there. |
| `ValueError: ... holds at most 64 MiB` | The file is too large for the helpers. Use SQL. |
| `RuntimeError: cannot reach the Lakehouse Studio API` | The cell could not reach the platform. Run the cell again, and tell an administrator if it keeps failing. |


## Libraries and %pip

`%pip` installs Python packages for one notebook and one person. Nothing is installed into the server's own Python, and other people's kernels of the same notebook are not affected.

| Cell | What it does |
|---|---|
| `%pip install requests==2.32.3 pandas` | Installs the packages (and what they need), then restarts Python. The cell prints pip's output as it runs and ends with "Python interpreter will be restarted." Variables and imports are gone; the packages are importable. |
| `%pip install -r requirements.txt` | The same for a requirements file in the workspace: a path relative to the notebook's folder or an absolute workspace path. You need CAN_VIEW on the file; a file you cannot see answers "No file found". |
| `%pip install /Workspace/Users/me/pkg-1.0-py3-none-any.whl` | A wheel stored in the workspace. |
| `%pip uninstall -y requests` | Takes the package out of the notebook's set and restarts Python. |
| `%pip list`, `%pip freeze`, `%pip show requests` | Read the environment. Nothing restarts. |
| `dbutils.library.restartPython()` | Restarts Python and keeps the installed packages. |

A second `%pip install` adds to the first; a new pin of the same package replaces the old one. A `%pip` cell must be alone in its cell, because Python restarts after it. The packages last as long as the notebook's Python session: "Restart kernel" in the notebook, an idle timeout and a server restart remove them, so put the `%pip` cell at the top. Job notebook tasks run their `%pip` cells the same way.

What is refused, with the reason in the cell: editable installs, version control addresses, `--trusted-host`, `--target`, `--prefix`, `--root`, `--user`, `--proxy`, `--cert`, constraints files, and (unless an administrator allows them) URLs, `--index-url`, `--extra-index-url` and `--find-links`. Packages are installed as prebuilt wheels only unless an administrator allows source builds. An administrator can also block or allow package names, turn installs off, or switch to offline mode, where only wheels in the wheel cache install. The messages name the setting, for example "kerpkg is blocked by the package policy set by your administrator (block list)." Pinning versions and hashes (`--hash=sha256:...` in a requirements file, which turns on pip's hash checking) is the safest way to install. See Package installs in the security guide.

Databricks does not restart Python after `%pip`; here it restarts automatically (see the reference page). Unlike Databricks, `%pip freeze > file` is not supported.
