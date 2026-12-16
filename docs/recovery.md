# Recovery and index maintenance

If data may be missing, stop new operations. Record the version, selected sources and cutoff. Preserve both the current database and your off-host backup. Restore into an isolated environment first. Check known historical values, newer points, Energy charts and shared tags. A full restore can replace newer measurements. Reconcile them before returning to service.

To roll back software, wait for jobs to finish, back up configuration and all data stores, replace the integration folder with a known compatible version and restart Core. If necessary restore matching configuration and storage together. Never edit HA storage while running. Verify connection scope and rescan before retrying. Removing the integration entry removes panel access. Local ignored IDs, mappings and request metadata can remain in HA storage. Removing the folder does not revert database changes.

## Mixed InfluxDB indexes

**Experimental. Risk of downtime and data loss.** Only for HA OS with the Community InfluxDB v1 app and an administrator terminal with HA CLI and Docker access. The helper has only been tested with simulated Supervisor commands in this release. Do not use it as an unattended repair.

1. Check the server error first. Permissions, network faults and unsupported retention policies require separate fixes. The read-only diagnostic checks shard directories. It cannot guarantee DELETE will work.
2. Take an off-host backup of the app, data and WAL and prove that restoration works. Plan a maintenance window, check free space and expect gaps. Cancel if uncertain.
3. Review the script. Copying does not run it. After separate terminal confirmation with `NAPRAW <database>` the helper stops the app, rebuilds indexes and attempts a restart. Missing measurements during downtime may be unrecoverable.
4. If interrupted, inspect the app, report and helper state. Do not restart while a rebuild is active. Preserve the files. Seek administrator assistance or restore a tested backup if necessary.
5. Check startup logs and incoming measurements. Reload the integration, rescan, compare any prior copies and only test deletion on disposable data.

## Release rehearsal

On isolated HA OS, restore a test app backup and prepare history with mixed indexes. Exercise a rejected deletion, cancellation, rebuild and restart. Compare control points and new measurements, delete one test range and restore the backup. Record versions and results. Stop on any unexpected change outside the approved scope.
