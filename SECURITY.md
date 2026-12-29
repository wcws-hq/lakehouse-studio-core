# Reporting a security issue

Use **Security > Report a vulnerability** on the upstream GitHub repository to send a private advisory to the maintainers. If the button is unavailable, ask a maintainer to enable private reporting without posting details of the issue. Do not put sensitive information in public issues, pull requests or discussions.

Include the affected version or commit, installation type, relevant settings, expected behavior and observed impact. Use synthetic data. Do not attach credentials, customer records, database files or unredacted logs. Test only on systems you control and have permission to use.

For server setup, see the [security guide](docs/security-guide.md) and [Linux sandbox instructions](docs/deploy.md#run-user-code-in-a-sandbox). Installing Ubuntu dependencies does not enable isolation. Configure the helper and select `required` for covered runs before giving others permission to execute code. Review the [scope and limitations](backend/SECURITY.md) for features that run as the platform user.
