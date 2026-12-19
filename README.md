# zincback

<p align="center">
  <img src="docs/zincback.png" width="800" alt="zincback: a folder is checked and packed into a chain of zip files (000, 001, 002) on a USB stick">
</p>

**zincback** (**Z**ip **INC**remental **BACK**up) backs up a folder as a *chain* of plain zip files: one full zip, followed by incremental zips that hold only the files that are new since the zips before them. Every file is read completely before it goes into a zip, so files with read errors (for example from bad sectors) never end up in the backup and are reported instead. Every run writes a log. A separate `check` command reads the whole source, compares it with the backup and can repair damaged files from the chain on request.

The backup is nothing but ordinary zip files: any zip tool can open them, and no manifest or database has to be kept in sync. zincback is written in Python and uses only the standard library.

## The chain

You give zincback a target folder. It holds one subfolder per chain and a folder with the logs:

```
/mnt/usb/backups/photos/
  chain_2026-11-02_00-39-44/
    photos_000_2026-11-02_00-39-44.zip    <- full zip, start of the chain
    photos_001_2026-12-19_15-20-03.zip    <- first increment
    photos_002_2027-01-05_21-11-40.zip
  chain_2027-06-01_10-00-00/              <- a later chain started with --full
    photos_000_2027-06-01_10-00-00.zip
  logs/
    2026-12-19_15-20-03_backup.log
    2027-01-05_21-11-40_backup_ERRORS.log
    2027-02-01_09-00-00_restore.log
```

- Zip names are `<base>_<seq>_<timestamp>.zip`: `<base>` is the name of the source folder, `<seq>` a sequence number with at least three digits (`000` is the full zip), `<timestamp>` the local time the zip was made.
- A chain folder is named `chain_<timestamp of its 000 zip>`. The **current chain** is the one whose name sorts last; backups and checks always work against it unless told otherwise.
- Inside every zip the top level is one folder `<base>/`, with the files below it under their relative paths.

## Installation

zincback needs Python 3.9 or newer. Install it from GitHub with any of:

```
uv tool install git+https://github.com/climberger/zincback
uv pip install git+https://github.com/climberger/zincback
pip install git+https://github.com/climberger/zincback
```

`python -m zincback` works the same as the `zincback` command.

## Usage

Start a chain with a full backup:

```
zincback backup --source ~/photos --target /mnt/usb/backups/photos --full
```

Add an increment with everything that is new since the zips of the current chain:

```
zincback backup --source ~/photos --target /mnt/usb/backups/photos
```

If nothing is new, zincback says `Nothing new since <last zip>.` and writes no zip.

See what would happen, without writing a zip (the files are still read and checked, and a log is written):

```
zincback backup --source ~/photos --target /mnt/usb/backups/photos --dry-run
```

Stop at the first unreadable file instead of skipping it:

```
zincback backup --source ~/photos --target /mnt/usb/backups/photos --fail-fast
```

Restore the current chain into a new or empty folder (the result is `<into>/<base>/...`):

```
zincback restore --target /mnt/usb/backups/photos --into ~/restored
zincback restore --target /mnt/usb/backups/photos --into ~/restored --chain chain_2026-11-02_00-39-44
```

Start a new chain at any time with `backup --full`. Existing chains are left untouched; from then on increments are based on the new chain only. Old chains can be deleted by hand when they are no longer needed.

There are no default paths: `--source`, `--target` and `--into` are always given explicitly, because removable drives do not always get the same mount point or drive letter. `--log-dir` puts the log somewhere other than `<target>/logs`.

## How "new" is decided

A file counts as backed up when its **path** appears in any zip of the current chain. Sizes, timestamps and contents are not compared by `backup`. Timestamps are useless for this anyway: zip stores local time without a time zone, so daylight saving time shifts them by an hour, and zip has only a two-second resolution.

Consequences:

- A file that is changed but keeps its path is not backed up again.
- Deleted files are not tracked; they simply stay in the older zips.

This fits append-only data such as crawl results, logs, photos or scans: files are written once and never changed. For data that changes, start a new chain with `--full` from time to time, or use a different tool.

## The read check

Every file that goes into a zip is read completely before it is written. Files up to 64 MiB are read into memory once and written from there, so the check costs no extra pass. Larger files are read once to check them and a second time to pack them; the two CRCs must match.

What it detects: read errors. A drive keeps a checksum for every sector; a sector that can no longer be read correctly makes the read fail instead of returning wrong data. Files locked by another program, without read permission, or deleted during the run are reported the same way. Such a read can take a long time while the drive retries.

What it cannot detect: a file that reads without error but whose content was already wrong when it was written. There is nothing to compare it with.

An unreadable file is logged as `READ ERROR`, **skipped**, and the run goes on with the other files. The summary lists every skipped file, the log gets the `_ERRORS` suffix and the exit code is 3. Because a skipped file is not in the chain, every later run tries it again and reports it again, until it can be read or is removed. If no new file can be read, no zip is written.

With `--fail-fast` the first unreadable file stops the run: no zip is written and the exit code is 1.

Empty files are backed up, but listed as warnings (`EMPTY`), because a crash while writing sometimes leaves empty files behind.

## Checking and repairing the source

```
zincback check --source ~/photos --target /mnt/usb/backups/photos
```

`check` reads every file of the source completely and compares its size and CRC32 with the chain (if a path is in several zips, the latest one counts). By default it **changes nothing**. Each file is classified as:

| Class | Meaning |
|---|---|
| `OK` | readable, same size and CRC as in the chain |
| `READ ERROR` | the file cannot be read (bad sector, locked, no permission) |
| `DIFFERS` | readable, but size or CRC differ from the chain: damaged or changed, zincback cannot tell which |
| `NOT BACKED UP` | readable, but in no zip of the chain |
| `MISSING` | in the chain, but not in the source |

Repairs only happen with explicit options:

- `--repair` replaces files with `READ ERROR` by their copy from the chain.
- `--repair-differs` also replaces files that `DIFFER`. It is a separate option so that a deliberate change is never overwritten by accident.
- `--restore-missing` restores missing files: all of them, or only those whose path below `<base>/` matches one of the given `fnmatch` patterns, e.g. `--restore-missing "2026/11-*/*" "2026/12/beach.jpg"`. Existing files are never overwritten.

For each repair, the copy from the chain is first extracted next to the damaged file (`.<name>.zincback-tmp`); reading it checks the CRC stored at backup time, so a damaged backup copy is reported as `BACKUP DAMAGED` and the source file is left alone. The damaged original is then moved into the **quarantine**, the copy is renamed into its place, and the file is read again to confirm the repair (`REPAIRED`, or `REPAIR FAILED`).

The quarantine is `zincback-quarantine/<run timestamp>/<base>/...` in the current working directory, or the folder given with `--quarantine-dir`. It is deliberately neither in the source, whose folder structure should not change, nor in the target, which holds only the backup. If the original cannot even be copied into the quarantine, a note `<name>.unreadable.txt` with the error is written there instead.

If files could not be read, check the disk (SMART values, `chkdsk` on Windows, `fsck` on Linux): a repaired file is written back to the same disk.

## Logs

Every run of `backup`, `restore` and `check` writes a log to `<target>/logs/` (or `--log-dir`), also dry runs, runs with nothing new and runs that stop with an error. The name is `<run start timestamp>_<command>.log`; if the run had problems, the file is renamed to `..._<command>_ERRORS.log` at the end so it stands out.

The log is plain UTF-8 text with one line per event: a header with the version, command line, paths and mode; one `ADDED` line per packed file with size and CRC32 (`WOULD ADD` in a dry run); one line per problem (`READ ERROR`, `RESTORE ERROR`, `DIFFERS`, ...); `EMPTY` and other warnings; and a footer with counts, sizes, duration and exit code.

```
2026-12-19 15:20:03 INFO           zincback 0.1.0 backup --source ~/photos --target /mnt/usb/backups/photos
2026-12-19 15:20:03 INFO           chain: chain_2026-11-02_00-39-44 (1 zip, 16662 files), 624 new files
2026-12-19 15:20:04 ADDED          photos/2026/12/beach.jpg 401233 crc=1a2b3c4d
2026-12-19 15:20:05 READ ERROR     photos/2026/12/dunes.jpg: [Errno 5] Input/output error
2026-12-19 15:20:40 INFO           result: photos_001_2026-12-19_15-20-03.zip, 623 added, 1 skipped, 0 empty, ...
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success (also "nothing new", also with empty-file warnings) |
| 1 | an error stopped the run (missing or invalid chain, non-empty `--into`, missing source, stop by `--fail-fast`, ...) |
| 2 | wrong command line usage |
| 3 | the run completed, but files could not be read (backup) or restored (restore), or `check` found files that are still damaged at the end of the run |

`MISSING` alone does not set exit code 3.

## Using an existing full zip as the start of a chain

If you already have a full zip of the folder, it can serve as the `000` of a chain, so the first increment holds only what is new since then. Copy it into a chain folder and rename it to the scheme, using one timestamp for both:

```
/mnt/usb/backups/photos/chain_2026-11-02_00-39-44/photos_000_2026-11-02_00-39-44.zip
```

The zip must have the folder name as its top folder (`photos/...`), as zips made with Windows Explorer or `zip -r photos.zip photos` do. Directory entries in it are ignored. Check the result with `zincback backup ... --dry-run` before writing the first increment.

## Safety

- Zips are written under a `.partial` name, closed, reopened and verified (every CRC, and exactly the files that were added) before they are renamed to their final name. An interrupted run never leaves a half zip that looks like a part of the chain; a leftover `.partial` produces a warning.
- Before every run the chain is validated: zip names, one base folder, sequence numbers `000..n` without gaps.
- `restore` only writes into a new or empty folder and never mixes a restore with existing data. A damaged entry is reported as `RESTORE ERROR` and the restore goes on with the other files.
- A file in the source is never left half written by a repair: the intact copy is put in place with an atomic rename.

## License

MIT, see [LICENSE](LICENSE).
