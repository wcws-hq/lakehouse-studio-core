# Lakehouse Studio core

Run SQL, notebooks, jobs, dashboards and data pipelines on your own infrastructure. The core requires no vendor account, activation key or license server. Workspace sign-in is separate and is enabled by default with `make start`.

![SQL editor showing a DuckDB query and monthly sales results from synthetic data](images/sql-editor.png)

<details>
<summary>Explore the built-in courses and interactive demos</summary>

![Learn page with hands-on courses for SQL, dbt, dashboards, jobs and the data catalog](images/learn.png)

</details>

## Run locally

Install [uv](https://docs.astral.sh/uv/), Node.js (20.9 minimum, supported LTS recommended), pnpm 10 and Make. From this checkout on macOS or Linux:

```sh
./install.sh --yes
make start
```

On Ubuntu 24.04, use `./install.sh --ubuntu-extras --yes` instead of the first command to install PostgreSQL 16, extensions, PgBouncer, PostgREST, Java 17 and sandbox prerequisites. This option uses sudo. [Install the sandbox separately](docs/deploy.md#run-user-code-in-a-sandbox) before allowing others to run code.

Open [localhost:3000](http://localhost:3000) on the same computer to create the first owner. Use `make doctor` to check the install and `make stop` to stop it. The installer downloads dependencies and installs the `lakehouse` CLI. Spark and Unity Catalog need a JDK and may fetch additional files. External AI providers receive data when configured and used.

For a shared server, use Linux. Read the [deployment guide](docs/deploy.md), [security model](docs/security-guide.md) and [backup and restore instructions](docs/operations.md) before granting access. Use a dedicated `LAKEHOUSE_HOME` from the first start. Keep data, keys, backups and configuration outside the checkout. A workspace backup is not a full server backup.

## License

Copyright 2026 Sohaib Khan. Original core material is licensed under [Apache 2.0](LICENSE). You may use, modify, redistribute and host the core commercially under those terms. Contributions are accepted under section 5 of Apache 2.0 unless separately agreed in writing. Contributors retain copyright in their work.

[Separate commercial terms](LICENSE_PROPRIETARY) apply only to original material in directories named `proprietary`. This distribution contains no such directories. Third-party material retains its own licenses. See [NOTICE](NOTICE), the [macOS arm64](THIRD_PARTY_LICENSES.md) and [Linux x86_64](THIRD_PARTY_LICENSES.linux-x86_64.md) inventories and the [licensing guide](docs/licensing.md).

## Participating

Read [Contributing](CONTRIBUTING.md) for setup, tests and issue reporting. Report suspected security issues [privately](SECURITY.md).

Lakehouse Studio is an independent project, not affiliated with or endorsed by Databricks, Inc. Product names and trademarks belong to their respective owners.
