# Contributing to Lakehouse Studio

## Report a problem

Search existing GitHub issues first. For a new bug, include the commit or release, operating system, CPU architecture, Node.js and pnpm versions, install command, smallest reproducible example with synthetic data, expected result and actual result. Remove private names, credentials, paths and customer data. For a feature request, explain the workflow and what you cannot do today.

Do not open a public issue for a suspected security problem. Use [private reporting](SECURITY.md).

## Submit a change

1. Fork the repository, create a branch and follow the [installation guide](README.md#run-locally). Work in a disposable workspace, never on customer data.
2. Keep the pull request focused. Include a regression test for a bug and update the user guide for changed behavior.
3. Run the relevant checks. `make lint` checks types, formatting rules and Python compilation. `make headers-check` verifies copyright headers. Run `make build` after web changes, then `make check-core` for page and API wiring against a disposable server.
4. Describe the problem, what changed, tests run and any compatibility or migration impact. Identify any checks you could not run.

Submit only material you have the right to contribute. See [licensing](docs/licensing.md) for Apache 2.0 contribution terms. Keep third-party attribution intact. For dependency changes, run `make licenses` on macOS arm64 and Linux x86_64 after installation. Review both inventories and the shared notices. Use `python3 scripts/gen_third_party.py --check` on each platform to verify the result.
