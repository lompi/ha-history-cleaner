# Maintainer checklist

Keep the project personal and best effort. Prioritize data loss and security, then compatibility, then features. Accept anonymous reproductions in English or Polish. Do not request private databases.

## Before opening the repository

- Check MIT attribution, the author and verified GitHub noreply address, image metadata and all commits. Review the current HACS rules, name and domain. Publish only the minimal initial commit when authorized.
- Use public GitHub Free, standard hosted Ubuntu workers and no paid runners, caches or artifact uploads. Check spending controls and account billing first. Keep Actions off during setup.
- Enable Issues, private security reporting and fork run approval for external contributors. Set default token permissions to read only. Create the pre-merge environment with Lompi as required reviewer, no secrets and no administrator bypass. Allow self-review while there is one maintainer. Only then set repository variable PRE_MERGE_CONFIGURED to true and enable Actions.
- Test both stages on a control PR. Require the GitHub Actions check history-cleaner-ci, up-to-date branches, resolved conversations and PRs on main. Block force pushes, deletion, direct pushes and bypass. Use squash merging. Require zero additional reviewers while solo. Check rejection, cancellation, skipped jobs, a new commit and a fork without secrets.
- Inspect actual billing and job limits after the first run. Scheduled and manual runs must use the same test commands. Refresh pinned maintenance versions in a reviewed PR. Treat the upstream beta as advisory.

## Release

Run make release from a clean main commit. Compare local and CI checksums and commit IDs. Check Hassfest, HACS Action, both guides, the installation package and an isolated HA OS repair and restore. Block on unsafe scope, configuration loss, credentials or falsely verified copies. Metadata and branch protections require real GitHub checks. CI must never publish.

Publish manually when authorized. Pilot the pre-release as a custom HACS repository. Verify all assets, update behavior and removal before inviting testers. Repeat for the release candidate. Confirm the stable transition before requesting default HACS inclusion. Update existing posts when distribution changes.

If maintenance changes hands, update maintainers, security contacts and HACS metadata. If Core covers the same use cases, document gaps and recommend migration when appropriate. Before archiving, announce the last tested version, finish pending jobs, explain backups and removal, and update the HACS listing.
