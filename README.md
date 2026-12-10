# netbox-catalog

NetBox is the service catalog. The status page and the launcher are generated from it, so a service is
described once and every list that shows it agrees.

## Model

A service is in the catalog when its NetBox **service record** carries the tag `catalog`. Use the record
of the running service on the host where it runs (for example `app:8080` on `server1`), not the proxy's
port 443 record; the URL people open goes in `catalog_url`. The catalog facts are:

| Fact | Where it lives in NetBox |
|---|---|
| name, host, port | the service record itself (parent device or VM, ports) |
| owner | the record's Owner (NetBox 4.4+) |
| purpose | first line of the record's comments |
| display name | `catalog_title` |
| URL | `catalog_url` |
| sign-in | `catalog_auth`: `authentik-forward-auth`, `authentik-oidc`, `local-login`, `api-token`, `none` |
| backup | `catalog_backup_marker`: path of the backup's `LAST_OK` file, or `none` |
| health check | `catalog_health_url` (any answer below 500 is up) |
| monitoring | `catalog_monitoring`: the probe or alert that watches it |
| tier | `catalog_tier`: `core`, `standard`, `best-effort` |
| portal card | `catalog_portal_section` (empty: launcher only) |
| launcher tile | `catalog_launcher` (default true) |

No plugin. Custom fields, one tag and the built-in owner. `netbox/schema.py` creates the schema
(idempotent; run it in `manage.py nbshell`).

Backup age is not stored in NetBox: it changes every night and would be stale. NetBox holds where the
marker is; the freshness comes from your monitoring (a `LAST_OK` age metric).

## Generator

`netbox_catalog.py` is standard-library Python 3.11+, GET requests only.

```sh
python3 netbox_catalog.py -c catalog.toml catalog            # normalised catalog as JSON
python3 netbox_catalog.py -c catalog.toml portal             # dry run: unified diff, nothing written
python3 netbox_catalog.py -c catalog.toml portal --write     # write the file atomically
```

The portal command rewrites only the blocks between marker lines in a TOML status-page file:

```toml
    # BEGIN netbox-catalog apps
    # END netbox-catalog apps
```

Everything outside the markers stays hand-written. Each generated row names its NetBox service id. A
catalog section with no marker in the file is reported, not invented. The output must parse as TOML
before it is written.

Fails closed: no token, an unreadable NetBox, or a broken marker exits 1 and leaves the file unchanged.
Records with no title or URL are skipped and reported.

## Launcher (Heimdall)

Heimdall has no API, so the launcher runs in three steps, each one readable before the next:

```sh
# 1. export the tiles (read-only)
ssh nas 'docker exec -i -u abc -e HOME=/tmp heimdall php /app/www/artisan tinker' < heimdall/export.php \
  | grep '^NBC-EXPORT:' > export.json
# 2. plan: prints new, changed, retired and untouched tiles; nothing is written
python3 netbox_catalog.py -c catalog.toml heimdall --export export.json
# 3. write the apply script, snapshot Heimdall's app.sqlite, then run it (one transaction)
python3 netbox_catalog.py -c catalog.toml heimdall --export export.json --php apply.php
ssh nas 'docker exec -i -u abc -e HOME=/tmp heimdall php /app/www/artisan tinker' < apply.php
```

Generated tiles are the ones in the Heimdall tag `catalog` (created on the first run, not pinned, page
`/tag/catalog`). Every other tile is hand-kept and never touched. On the first run, `[heimdall.adopt]` names
existing tiles to take over (catalog title = Heimdall item id); later runs match tiles in the tag by title.
A tile in the tag whose service left the catalog is soft-deleted. The plan travels into PHP as base64 JSON,
so no catalog text is ever read as code.

## Config

```toml
[netbox]
url = "https://netbox.example.internal"
token_file = "~/.config/netbox-catalog/token"   # mode 600; NETBOX_TOKEN overrides
tag = "catalog"

[hosts]            # NetBox device name -> host label on the page
server1 = "S1"

[portal]
file = "status.toml"

[portal.rows.Files]   # page-only keys for one generated row, by catalog title
log = "(?i)files"

[heimdall]
tag_slug = "catalog"
[heimdall.adopt]      # first run only: catalog title = existing Heimdall item id
Files = 7
```

Use a NetBox user with view-only permissions and a token with writes disabled.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

## Licence

MIT.
