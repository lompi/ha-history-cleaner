# Security and potential data loss

Stop write operations immediately if a source, date boundary or entity selection looks wrong. Preserve backups and record affected versions without posting personal data.

Use **Security → Report a vulnerability** on the project repository when private reporting is enabled. If the private form is unavailable, wait for a private channel. Never put sensitive details in public issues or pull requests.

Include a minimal synthetic example, the expected scope, observed result, Core version, database engine and integration version. Exclude credentials, URLs with tokens, database exports, configuration directories, real entity IDs and full logs.

The latest beta is the focus of fixes. Data loss and security take priority. There is no guaranteed response time. A maintainer should reproduce the problem on isolated data, warn affected users, add a regression test and rerun the release suite.
