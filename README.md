# Knight Hawk

Investigation intelligence for police work: **case management**, **similar-case search**, **CDR analysis** (call detail records) and **IPDR analysis** (internet sessions), with one chain of custody and audit trail across all of them.

- Backend: FastAPI (Python 3.12), Alembic migrations, PostgreSQL with pgvector and PostGIS.
- Frontend: React and Mantine. The CDR and IPDR screens are served from `frontend/cdr-dist` and `frontend/ipdr-dist`.
- One PostgreSQL database holds everything. The IPDR and CDR modules run inside the same backend process.

## Run it

Local (Docker Desktop): `docker compose -p case-search --profile app up -d`, then open http://localhost:9000 (health: `/api/health`). The compose `db` service (profile `localdb`) is only for a purely local database; this project normally points at the shared Azure PostgreSQL through `.env` (`POSTGRES_HOST`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`). Never commit `.env`.

Azure App Service: build `deploy/azure-zip/build-zip.ps1`, then `az webapp deploy --type zip --async true` (resource group `Pramod_rg`, app `pramod-test-2`). Local and Azure share one database, so a schema change reaches both at once; the app that runs the older code can break until it is deployed too.

More guides: `docs/` (deployment, security review, CDR and case-management design, handover).

---

# Database reference

Everything below describes the live database `pramod-test-2` (PostgreSQL 14.24) as read on **2026-12-04**. Row counts are a snapshot and change as people work. Table and column lists are generated from the database itself, so they match what is really there. No personal data values are written in this file, only column names.

## 1. At a glance

| | |
|---|---|
| Database | `pramod-test-2` on `pramod-test-server.postgres.database.azure.com`, port 5432, SSL required |
| Size | 56 MB (129 tables, 5 views, 26,750 rows in total) |
| Extensions | `btree_gist` 1.6, `pg_trgm` 1.6, `plpgsql` 1.0, `postgis` 3.6.4, `vector` 0.8.7 |
| Schemas | `public` (main application), `cdr` (CDR analysis), `ipdr` (IPDR analysis) |
| Migration state | main `0029`, IPDR `0025_allow_same_file_in_cases`, CDR import `f3b8a1c6d7e2`, CDR location `0008_tower_india_admin` |

| Schema | Tables and views | Rows now | Size | What it is for |
|---|---:|---:|---:|---|
| `public` | 61 | 15,181 | 27 MB | Accounts, organisation, case management (cases, team, history, evidence, reports, audit), integrations, and the similar-case search library. Also PostGIS system objects. |
| `cdr` | 30 | 4,513 | 5088 kB | CDR analysis: imports, call records, custody, audit, tower master data, location findings. |
| `ipdr` | 28 (+15 daily partitions) | 7,056 | 6224 kB | IPDR analysis: operators, uploads, internet sessions, NAT and AAA logs, subscriber data, threat intelligence, anomalies, signed exports, audit ledger. |

Before the CDR merge, the CDR module used four extra schemas (`cdr_d1`, `cdr_contract`, `cdr_audit`, `cdr_d3`). They were merged into the one `cdr` schema by migration 0029 and the startup provisioning; no data was copied or lost (113 tables matched by row count and checksum). A dump taken just before is `backups/pramod-test-2_BEFORE-CDR-MERGE_*.dump` (not in git).

## 2. How the data is organised

- **Case management (`public`)** is the system of record for investigations. A case family (`KH-2026-0007`) owns folders, members, a hash-chained history (`case_entries`), notes (`artifacts` and their append-only `artifact_versions`), evidence (`evidence_*`), and signed PDF reports (`report_exports`).
- **Append-only tables.** Many tables are write-once by design (triggers refuse UPDATE and DELETE): history entries, artifact versions, evidence versions, integrity checks, report records, verification checks, authorization events, audit events. A correction is a new row, never an edit.
- **Hash chains.** The case history, the audit log, CDR custody and the IPDR audit ledger each link every row to the one before with a hash, so a changed row breaks the chain and is detected.
- **Evidence files** live outside the tables: case evidence in the write-once evidence store, CDR location files in `data/cdr/d3-store` (encrypted), IPDR export packages under `data/exports`. The tables hold their SHA-256 and where they are kept. On a Docker install these folders sit in the volume `case-search_appdata`; a report whose row is in the shared database but whose file was written on another machine can't be downloaded here.
- **Case id.** `KH-YYYY-NNNN` is the common key: `public.case_families.display_id`, `ipdr.case_links.case_ref`, `cdr.*.case_id`.
- **Report check.** "Check a report file" hashes an uploaded PDF and looks for it in `public.report_exports` (case reports), `ipdr.exports.files` (IPDR export PDFs), `cdr.audit_events` (CDR analysis reports, action `report.export`) and `cdr.d3_file_object` (CDR location reports). Each check is recorded in `public.report_verifications`.
- **Logins (roles).** `cdr_contract_reader`, `cdr_it_audit_r`, `cdr_it_audit_w`, `cdr_it_d2`, `cdr_it_migrator`, `cdr_it_reader`, `cm_runtime`, `d3_app`, `d3_owner`, `ipdr_app`, `ipdr_owner`, and the server's admin login (name in `.env`). The application connects with the login set in `.env` (`POSTGRES_USER`), or with one optional single login set by `KH_DB_USER` / `KH_DB_PASSWORD`; the per-module logins are used by their modules where configured. Passwords are never stored in this repository.
- **Programmed objects.** 101 triggers on 75 tables (append-only and status-only guards, chain checks) and functions in `public` (PostGIS and Knight Hawk), `cdr` (23) and `ipdr` (10).
- **File naming.** PDFs are saved as `<case>-<kind>-<number>-v1.pdf`: `RPT` case report, `IPDR` export PDF, `CDR` analysis report, `CDRL` location report (for example `KH-2026-0007-IPDR-0001-v1.pdf`).

## 3. Schema `public` (main application)

Migrations: `backend/alembic/versions` (head `0029`).

#### Organisation, people and access

| Table | Rows now | What it holds |
|---|---:|---|
| `organizations` | 1 | A police organisation (tenant) |
| `police_stations` | 1 | A police station of an organisation. Only its status fields can change. |
| `officer_registry` | 4 | The list of real officers. Only its status fields can change. |
| `users` | 6 | All application accounts (username, name, password hash, role, clearance, organisation, station role, officer link, e-mail, phone, photo, lock state, last login). |
| `user_stations` | 5 | Which station a user may see (an Administrator several, a Supervisor or Investigator one; a Super Admin needs none). Only its status fields can change. |
| `user_mfa` | 0 | A user's two-step verification (TOTP, phase CM-7) |
| `authorization_events` | 20 | A change to who may access a case, or to an account's role, stations or password. Append-only: rows are never edited or deleted. |
| `case_access_grants` | 0 | Need-to-know access to one case above the user's clearance. |

#### Case management: case, team, status and history

| Table | Rows now | What it holds |
|---|---:|---|
| `case_families` | 7 | One investigation for its whole life. Only its status fields can change. |
| `case_members` | 9 | A person's part in one case. Only its status fields can change. |
| `case_folders` | 63 | A folder of a case. Append-only: rows are never edited or deleted. |
| `case_entries` | 17 | One entry of a case's history. Append-only: rows are never edited or deleted. |
| `case_status_events` | 7 | Every change of one of the four statuses. Append-only: rows are never edited or deleted. |
| `case_official_references` | 4 | An official reference (FIR, complaint, court case number). Append-only: rows are never edited or deleted. |
| `case_number_changes` | 0 | A change of a case's number (KH-2026-0001 -> ...), made by whoever oversees the case. Append-only: rows are never edited or deleted. |
| `case_links` | 0 | The index of case links (links.py). Append-only: rows are never edited or deleted. |
| `investigation_tasks` | 0 | A task on a case's board. Only its status fields can change. |
| `task_events` | 0 | Every change of a task (created, status, assignee). Append-only: rows are never edited or deleted. |
| `comments` | 0 | A comment on a case, an exhibit, a note or a task. Append-only: rows are never edited or deleted. |
| `notifications` | 18 | A notice for one user. Only its status fields can change. |
| `case_messages` | 2 | A message between people on a case's team: to the whole team (recipient empty) or privately to one member. |
| `case_chat_reads` | 2 | How far one person has read one conversation of one case ("group" or the other person's id) |

#### Case content: notes and versions

| Table | Rows now | What it holds |
|---|---:|---|
| `artifacts` | 15 | A note, analysis, summary… as a whole, in one folder of the case; its content is in its versions. Only its status fields can change. |
| `artifact_versions` | 15 | One version of an artifact. Append-only: rows are never edited or deleted. |

#### Evidence

| Table | Rows now | What it holds |
|---|---:|---|
| `evidence_items` | 1 | An original exhibit, in one folder of the case. Only its status fields can change. |
| `evidence_versions` | 1 | The original version of an exhibit: exactly one per item. Append-only: rows are never edited or deleted. |
| `evidence_objects` | 1 | The bytes of a file, stored once per SHA-256 in the write-once evidence store (storage.py). Append-only: rows are never edited or deleted. |
| `evidence_source_references` | 0 | Where an exhibit came from in another system (provenance). Append-only: rows are never edited or deleted. |
| `evidence_integrity_checks` | 6 | A re-computation of a stored file's SHA-256. Append-only: rows are never edited or deleted. |
| `chain_of_custody_events` | 2 | One event in an exhibit's chain of custody. Append-only: rows are never edited or deleted. |

#### Reports and audit

| Table | Rows now | What it holds |
|---|---:|---|
| `report_exports` | 1 | A PDF report generated for a case as of one history entry: the file's SHA-256 and where it is kept. Append-only: rows are never edited or deleted. |
| `report_verifications` | 17 | A check of a report file against its recorded hash: the stored copy, or a copy someone submitted. Append-only: rows are never edited or deleted. |
| `report_downloads` | 1 | A report file handed out through a one-time link: the export log. Append-only: rows are never edited or deleted. |
| `audit_events` | 3,117 | Who did what, when. |
| `audit_checkpoints` | 10 | A signed record of the audit chain at one point, also kept as a file in the write-once store. Append-only: rows are never edited or deleted. |
| `job_runs` | 33 | One run of a scheduled job of the worker (scripts/worker.py), or of the same check started by hand. Append-only: rows are never edited or deleted. |

#### Governance

| Table | Rows now | What it holds |
|---|---:|---|
| `legal_holds` | 0 | A legal hold on a case: while it is active, the case can't be archived and no retention decision can be approved. Only its status fields can change. |
| `retention_policies` | 0 | How long closed cases are kept before their retention is reviewed. Only its status fields can change. |
| `retention_decisions` | 0 | A formal retention decision about one case: proposed by one person, decided by another (two-person rule). Only its status fields can change. |

#### Integrations

| Table | Rows now | What it holds |
|---|---:|---|
| `integration_sources` | 1 | An outside system allowed to add findings to cases (Log Analyzer, CDR/IPDR, OSINT, alerts…), with its access policy. Only its status fields can change. |
| `integration_source_events` | 1 | A change to an integration source: registered, disabled, enabled, key rotated. Append-only: rows are never edited or deleted. |
| `integration_imports` | 0 | One finding received from an outside system and added to a case: its provenance. Append-only: rows are never edited or deleted. |
| `integration_indicators` | 0 | An identifier named by an imported finding (IP, domain, phone, IMEI, IMSI…), to match it across cases. Append-only: rows are never edited or deleted. |

#### Case Intelligence (search inside a case)

| Table | Rows now | What it holds |
|---|---:|---|
| `object_texts` | 14 | The text of one content, read once (Case Intelligence's index). Append-only: rows are never edited or deleted. |
| `object_pages` | 14 | The cleaned text of one page (timelines and citations read it). Append-only: rows are never edited or deleted. |
| `object_chunks` | 8 | A passage, the unit of search inside a case. Only its status fields can change. |

#### Similar-case search library and uploads

| Table | Rows now | What it holds |
|---|---:|---|
| `cases` | 100 | The historical case library searched by Similar-case search: Indian Supreme Court judgments (see docs/DATASET.md) with title, category, court, status, summary, outcome, dates, parties, officials and the search vector. Imported, not created by investigators. |
| `case_documents` | 100 | A source file belonging to a case (e.g. a judgment PDF) |
| `document_pages` | 838 | Cleaned text of one page, kept so pages can be shown and cited without re-reading the file. |
| `document_chunks` | 1,240 | A passage of document text: the unit that keyword and semantic search work on. |
| `document_provisions` | 253 | A statutory provision cited in a document, found automatically (see app/explain/provisions.py) |
| `case_events` | 623 | One entry on a case timeline, always linked back to where it came from. |
| `case_entities` | 89 | A named thing a document mentions (for now: courts and tribunals), found automatically. |
| `ingestion_runs` | 1 | One execution of an import, for provenance ("which run brought this record in?") |
| `uploads` | 0 | A new case document uploaded to find similar historical cases. |
| `upload_chunks` | 0 | Passages of an uploaded document (page range, text, word count, embedding) used to find similar historical cases. Empty: no upload pending. |

#### Technical

| Table | Rows now | What it holds |
|---|---:|---|
| `idempotency_keys` | 12 | The first answer to a create request sent with an Idempotency-Key, so a repeat returns it instead of a duplicate. Append-only: rows are never edited or deleted. |
| `alembic_version` | 1 | Alembic marker: which revision of the main migration chain (`backend/alembic`) is applied. |

#### PostGIS system objects

| Table | Rows now | What it holds |
|---|---:|---|
| `spatial_ref_sys` | 8,500 | PostGIS reference table of coordinate systems (about 8,500 standard entries). System data, not Knight Hawk data. |
| `geometry_columns` | view | VIEW from PostGIS: lists geometry columns. System object. |
| `geography_columns` | view | VIEW from PostGIS: lists geography columns. System object. |

## 4. Schema `cdr` (CDR analysis)

Migrations: `backend/cdr_alembic/import` (head `f3b8a1c6d7e2`) and `backend/cdr_alembic/location` (head `0008_tower_india_admin`); the schema itself is provisioned at startup by `backend/app/cdr/provisioning/provision.py`.

#### Import of CDR files

| Table | Rows now | What it holds |
|---|---:|---|
| `import_batches` | 9 | One CDR import run: case, status, file and row counts (accepted, rejected, duplicate), operator, timezone, date range, who and when. |
| `source_files` | 9 | Each uploaded CDR file: name, format, media type, size, SHA-256, storage key, who received it and when, status, parse options, and row counts. |
| `evidence_blob` | 6 | Copies of uploaded CDR source files kept inside the database (storage key, SHA-256, size, number of chunks), so evidence survives a lost disk. |
| `evidence_blob_chunk` | 6 | The binary chunks of each `evidence_blob` (storage key, sequence number, data). |
| `evidence_withdrawal` | 0 | A source file withdrawn from a case (reason, who, when). The file is kept; its records are no longer used. |
| `validation_errors` | 15 | A row-level problem found while importing CDR records (row, field, source value, error code, severity, message). |
| `duplicate_detections` | 52 | Each duplicate found during an import (duplicate file, or duplicate record within or across files) and what was done about it. |
| `record_identities` | 279 | Identity of each stored record per case (its fingerprint) so a re-uploaded record is recognised as a duplicate. |

#### The call records and their contract views

| Table | Rows now | What it holds |
|---|---:|---|
| `cdr_records` | 279 | The parsed call detail records: one row per call, SMS or data event (A party, B party, time, duration, call type, IMEI, IMSI, tower, LAC, operator), tied to its source file and row. |
| `cdr_records_v1` | view | VIEW. The stable, versioned contract view over `cdr_records` that the analysis code reads (UTC and local times, durations, source references). |
| `source_files_v1` | view | VIEW. The stable, versioned contract view over `source_files` (evidence id, recorded SHA-256, status). |
| `custody_events_v1` | view | VIEW. The stable, versioned contract view over `custody_events` (public details only). |

#### Chain of custody and audit

| Table | Rows now | What it holds |
|---|---:|---|
| `custody_events` | 99 | Hash-linked chain of custody of each uploaded source file (received, hashed, parsed, withdrawn...), per case and import. |
| `analysis_custody_events` | 767 | Hash-linked chain of custody for CDR analysis: every analysis action on a case (search, graph, report...) is chained to the previous one (`previous_event_hash`, `event_hash`) and points to its audit event. |
| `audit_events` | 2,589 | Who did what, when. |

#### Analyst work

| Table | Rows now | What it holds |
|---|---:|---|
| `number_label_events` | 6 | Append-only events giving a phone number a label in a case (for example suspect, victim), with a note and who set it. |
| `analyst_note` | 0 | A free-text note an analyst attached to a location finding. |
| `case_registry` | 0 | Registry of case ids known to the CDR module. Empty in this database: cases come from the main application. |
| `case_access` | 0 | Which CDR users (subjects) were granted access to which case. Empty: access follows the main application's case teams. |

#### Location analysis and towers

| Table | Rows now | What it holds |
|---|---:|---|
| `cell_tower_version` | 10 | Cell tower master data, versioned: one row per version of a tower (network generation, MCC/MNC, area code, cell identity, site, latitude/longitude, address, district, validity, verification status). Used to place records on the map. |
| `cell_tower_verification_log` | 0 | Append-only log of every change of a cell tower version's verification status (old status, new status, note, who). |
| `tower_import_batch` | 4 | One tower master-data import (file, operator, identifier format, effective date, status) with counts of rows accepted, rejected, warned, new versions, closed versions and unchanged. |
| `tower_import_error` | 0 | A row-level problem found in a tower import (row number, field, error code, severity, message, raw row). |
| `location_finding` | 0 | A saved result of a location analysis (type, parameters, result, rule version) with its review status and reviewer. |
| `summary_final` | 0 | A finalised, signed-off summary of a location analysis: parameters, the snapshot, its SHA-256, rule version, who finalised it and when. |
| `d3_file_object` | 8 | Index of the encrypted files of the location module (reports, tower CSVs): purpose, status, case, name, sizes, SHA-256 of content and ciphertext, storage path, key version, scan result. The bytes are in the file store on disk, not in the database. |
| `d3_event_outbox` | 373 | Outbox of location-module events waiting to be delivered to other systems (payload, hash, delivery status, attempts, lease). Guarantees events are delivered once and in order. |
| `d3_outbox_delivery_log` | 0 | Append-only delivery history (no UPDATE/DELETE/TRUNCATE; trigger + grants) |

#### Technical

| Table | Rows now | What it holds |
|---|---:|---|
| `alembic_version_import` | 1 | Alembic marker: which revision of the CDR import migration chain (`backend/cdr_alembic/import`) is applied. |
| `alembic_version_location` | 1 | Alembic marker: which revision of the CDR location migration chain (`backend/cdr_alembic/location`) is applied. |

## 5. Schema `ipdr` (IPDR analysis)

Migrations: `backend/ipdr_alembic/versions` (head `0025_allow_same_file_in_cases`).

#### Cases, users and access

| Table | Rows now | What it holds |
|---|---:|---|
| `case_links` | 7 | The IPDR module's list of cases (case reference `KH-...`, title, status, who opened and closed it). Exports and data are tied to these. |
| `app_user` | 1 | IPDR user accounts (username, name, password hash, lock and failed-login counters, two-step verification state). |
| `app_role` | 7 | The IPDR role catalogue (role code and description). |
| `user_role` | 4 | Which IPDR role each IPDR user holds (who granted it and when). |
| `mfa_recovery_code` | 0 | Hashed one-time recovery codes for IPDR two-step verification. |
| `unmask_grants` | 0 | Time-limited approvals to see unmasked personal data for one case (justification, requested, approved by, expires, revoked). Empty: nothing unmasked yet. |

#### Operators and uploads

| Table | Rows now | What it holds |
|---|---:|---|
| `operators` | 1 | The telecom operators whose data is held (code, name, type, MCC, MNC, timezone, clock-skew tolerance, subscriber networks). |
| `ingest_batches` | 6 | Each file uploaded to IPDR: operator, kind of data, original name, size, SHA-256, legal reference, who received it, parser name and version, status, and counts of records received, parsed and rejected. The chain-of-custody starting point. |
| `ingest_rejects` | 0 | Records of an upload that could not be parsed (reason code, detail, raw excerpt). |

#### Internet sessions (the IPDR data)

| Table | Rows now | What it holds |
|---|---:|---|
| `ipdr_flow` | 2,284 | PARTITIONED TABLE (one partition per day). The core IPDR data: one row per internet session or flow (subscriber IP and port, NAT public IP and port, destination IP, port and domain, protocol, bytes up and down, start, end, duration). See the partitions list below. |
| `ipdr_flow_default` | 0 | Catch-all partition of `ipdr_flow` for rows outside the daily partitions. |
| `flow_template` | 0 | NetFlow/IPFIX templates received from an exporter (needed to decode flow records). Empty when only file-based data is loaded. |
| `aaa_session` | 90 | RADIUS/AAA accounting sessions from the operator: which subscriber (MSISDN, IMSI, IMEI) had which framed IP between start and stop, on which cell and radio type. Used to map an IP address to a person. |
| `nat_translation` | 90 | Carrier-grade NAT logs: which private IP and port range was mapped to which public IP and port range, for how long. Used to resolve a public IP and port back to a subscriber. |

#### Subscriber, device, call and cell data

| Table | Rows now | What it holds |
|---|---:|---|
| `subscriber_profile` | 4 | Subscriber details supplied by the operator (MSISDN, IMSI, IMEI, name, address, e-mail, ID document, connection type, activation date, device model). Personal data: masked in exports unless an unmask grant exists. |
| `device_artefact` | 28 | Device-related evidence tied to a subscriber and time (artefact type, URL, host, title, source, note). |
| `cdr_record` | 102 | Call detail records supplied by an operator alongside IPDR data (record type, direction, A and B numbers, IMSI, IMEI, time, duration, cell, LAC). |
| `cell_site` | 114 | Cell site master data supplied by the operator (cell id, site name, coordinates, azimuth, coverage, city, state, address, radio type). |

#### Threat intelligence and GeoIP

| Table | Rows now | What it holds |
|---|---:|---|
| `ti_feed_snapshot` | 5 | Each loaded threat-intelligence feed version (feed, label, source URL, SHA-256, indicator count, who loaded it). |
| `ti_indicator` | 50 | Threat-intelligence indicators (IP network, domain or URL, category, confidence, score, validity). |
| `ti_match` | 1,520 | Hits between flows and threat-intelligence indicators (which flow, which indicator, matched on what). |
| `geoip_version` | 2 | Each loaded GeoIP database version (source, label, SHA-256, record count, which one is active). |
| `geoip_range` | 76 | IP ranges of the loaded GeoIP database (network, country, region, city, coordinates, ASN and organisation). |

#### Anomaly detection

| Table | Rows now | What it holds |
|---|---:|---|
| `anomaly_run` | 12 | One run of the anomaly detectors (model version, time range, detectors, parameters, how many anomalies found and inserted). |
| `anomaly` | 10 | A detected anomaly (detector, subject, time window, observed value against the baseline, robust z-score, explanation) with its triage status and who triaged it. |

#### Exports and audit

| Table | Rows now | What it holds |
|---|---:|---|
| `exports` | 10 | Signed export packages produced for a case: who made it, format, the query and its SHA-256, row count, masked or unmasked, justification, recipient, file list with hashes, manifest hash, Ed25519 signature, key fingerprint, and deletion tombstone. |
| `audit_ledger` | 348 | Hash-chained audit ledger of everything done in IPDR (who, action, target, case, justification, client IP, outcome, previous hash and own hash). Append-only. |

#### Technical

| Table | Rows now | What it holds |
|---|---:|---|
| `alembic_version` | 1 | Alembic marker: which revision of the IPDR migration chain (`backend/ipdr_alembic`) is applied. |

`ipdr_flow` partitions (one per day, same columns as the parent; the data of a day is in its partition): `ipdr_flow_p20261027`, `ipdr_flow_p20261028`, `ipdr_flow_p20261029`, `ipdr_flow_p20261030`, `ipdr_flow_p20261031`, `ipdr_flow_p20261101`, `ipdr_flow_p20261102`, `ipdr_flow_p20261103`, `ipdr_flow_p20261104`, `ipdr_flow_p20261105`, `ipdr_flow_p20261106`, `ipdr_flow_p20261107`, `ipdr_flow_p20261108`, `ipdr_flow_p20261109`, `ipdr_flow_p20261122`, and `ipdr_flow_default`.

## 6. Column reference

Click a table to see all its columns (type, whether empty is allowed, primary key) and foreign keys.

### 6.1 Schema `public`

<details>
<summary><code>public.organizations</code> - table, 1 rows, 4 columns</summary>

A police organisation (tenant)

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `code` | character varying(8) | no |  |
| `name` | character varying(200) | no |  |
| `created_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>public.police_stations</code> - table, 1 rows, 8 columns</summary>

A police station of an organisation. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `code` | character varying(16) | no |  |
| `name` | character varying(200) | no |  |
| `district` | character varying(200) | yes |  |
| `status` | character varying(16) | no |  |
| `created_by` | uuid | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.officer_registry</code> - table, 4 rows, 9 columns</summary>

The list of real officers. Only its status fields can change.

Personal or sensitive columns: `full_name`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `officer_number` | character varying(32) | no |  |
| `full_name` | character varying(200) | no |  |
| `rank` | character varying(64) | no |  |
| `station_id` | uuid | no |  |
| `highest_role` | character varying(16) | no |  |
| `created_by` | uuid | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (station_id) REFERENCES police_stations(id)`

</details>

<details>
<summary><code>public.users</code> - table, 6 rows, 22 columns</summary>

All application accounts (username, name, password hash, role, clearance, organisation, station role, officer link, e-mail, phone, photo, lock state, last login).

Personal or sensitive columns: `password_hash`, `must_change_password`, `email`, `phone`, `photo_data`, `photo_updated_at`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `username` | character varying(64) | no |  |
| `display_name` | character varying(128) | no |  |
| `password_hash` | text | no |  |
| `role` | character varying(16) | no |  |
| `clearance` | character varying(16) | no |  |
| `is_active` | boolean | no |  |
| `failed_logins` | integer | no |  |
| `locked_until` | timestamp with time zone | yes |  |
| `last_login_at` | timestamp with time zone | yes |  |
| `created_at` | timestamp with time zone | no |  |
| `organization_id` | uuid | yes |  |
| `org_role` | character varying(16) | no |  |
| `officer_id` | uuid | yes |  |
| `org_role_since` | timestamp with time zone | yes |  |
| `must_change_password` | boolean | no |  |
| `email` | character varying(200) | yes |  |
| `phone` | character varying(40) | yes |  |
| `job_title` | character varying(100) | yes |  |
| `profile_updated_at` | timestamp with time zone | yes |  |
| `photo_data` | bytea | yes |  |
| `photo_updated_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (officer_id) REFERENCES officer_registry(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.user_stations</code> - table, 5 rows, 7 columns</summary>

Which station a user may see (an Administrator several, a Supervisor or Investigator one; a Super Admin needs none). Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `user_id` | uuid | no |  |
| `station_id` | uuid | no |  |
| `assigned_by` | uuid | yes |  |
| `assigned_at` | timestamp with time zone | no |  |
| `revoked_by` | uuid | yes |  |
| `revoked_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (assigned_by) REFERENCES users(id)`
- `FOREIGN KEY (revoked_by) REFERENCES users(id)`
- `FOREIGN KEY (station_id) REFERENCES police_stations(id)`
- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.user_mfa</code> - table, 0 rows, 5 columns</summary>

A user's two-step verification (TOTP, phase CM-7)

Personal or sensitive columns: `secret_encrypted`.

| Column | Type | Null | Key |
|---|---|---|---|
| `user_id` | uuid | no | PK |
| `secret_encrypted` | text | no |  |
| `confirmed_at` | timestamp with time zone | yes |  |
| `last_step` | bigint | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.authorization_events</code> - table, 20 rows, 10 columns</summary>

A change to who may access a case, or to an account's role, stations or password. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | yes |  |
| `user_id` | uuid | no |  |
| `change` | character varying(32) | no |  |
| `old_value` | character varying(64) | yes |  |
| `new_value` | character varying(64) | yes |  |
| `actor_id` | uuid | no |  |
| `reason` | text | yes |  |
| `at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_access_grants</code> - table, 0 rows, 7 columns</summary>

Need-to-know access to one case above the user's clearance.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_id` | uuid | no |  |
| `user_id` | uuid | no |  |
| `reason` | text | no |  |
| `granted_by` | character varying(64) | no |  |
| `expires_at` | timestamp with time zone | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`
- `FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.case_families</code> - table, 7 rows, 23 columns</summary>

One investigation for its whole life. Only its status fields can change.

Personal or sensitive columns: `reported_by_phone`, `reported_by_email`, `reported_by_address`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `display_id` | character varying(32) | no |  |
| `year` | integer | no |  |
| `sequence` | integer | no |  |
| `title` | character varying(300) | no |  |
| `case_type` | character varying(64) | no |  |
| `description` | text | no |  |
| `priority` | character varying(16) | no |  |
| `classification` | character varying(16) | no |  |
| `jurisdiction` | character varying(200) | yes |  |
| `supervisor_id` | uuid | yes |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |
| `workflow_status` | character varying(32) | no |  |
| `official_status` | character varying(64) | yes |  |
| `station_id` | uuid | no |  |
| `description_html` | text | yes |  |
| `reported_by_unknown` | boolean | no |  |
| `reported_by_name` | character varying(200) | yes |  |
| `reported_by_phone` | character varying(40) | yes |  |
| `reported_by_email` | character varying(200) | yes |  |
| `reported_by_address` | character varying(500) | yes |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (station_id) REFERENCES police_stations(id)`
- `FOREIGN KEY (supervisor_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_members</code> - table, 9 rows, 8 columns</summary>

A person's part in one case. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `user_id` | uuid | no |  |
| `role` | character varying(16) | no |  |
| `granted_by` | uuid | no |  |
| `granted_at` | timestamp with time zone | no |  |
| `revoked_by` | uuid | yes |  |
| `revoked_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (granted_by) REFERENCES users(id)`
- `FOREIGN KEY (revoked_by) REFERENCES users(id)`
- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_folders</code> - table, 63 rows, 6 columns</summary>

A folder of a case. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `name` | character varying(100) | no |  |
| `system` | boolean | no |  |
| `added_by` | uuid | no |  |
| `added_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (added_by) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`

</details>

<details>
<summary><code>public.case_entries</code> - table, 17 rows, 12 columns</summary>

One entry of a case's history. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_family_id` | uuid | no |  |
| `seq` | integer | no |  |
| `kind` | character varying(24) | no |  |
| `actor_id` | uuid | no |  |
| `at` | timestamp with time zone | no |  |
| `subject_type` | character varying(24) | yes |  |
| `subject_id` | character varying(64) | yes |  |
| `summary` | text | no |  |
| `details` | jsonb | no |  |
| `prev_hash` | character varying(64) | yes |  |
| `entry_hash` | character varying(64) | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`

</details>

<details>
<summary><code>public.case_status_events</code> - table, 7 rows, 8 columns</summary>

Every change of one of the four statuses. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_family_id` | uuid | no |  |
| `field` | character varying(16) | no |  |
| `old_value` | character varying(64) | yes |  |
| `new_value` | character varying(64) | no |  |
| `actor_id` | uuid | no |  |
| `reason` | text | yes |  |
| `at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`

</details>

<details>
<summary><code>public.case_official_references</code> - table, 4 rows, 9 columns</summary>

An official reference (FIR, complaint, court case number). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `ref_type` | character varying(32) | no |  |
| `number` | character varying(64) | no |  |
| `issuing_authority` | character varying(200) | yes |  |
| `ref_date` | date | yes |  |
| `source` | character varying(64) | no |  |
| `recorded_by` | uuid | no |  |
| `recorded_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (recorded_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_number_changes</code> - table, 0 rows, 8 columns</summary>

A change of a case's number (KH-2026-0001 -> ...), made by whoever oversees the case. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_family_id` | uuid | no |  |
| `organization_id` | uuid | no |  |
| `old_number` | character varying(32) | no |  |
| `new_number` | character varying(32) | no |  |
| `reason` | text | no |  |
| `changed_by` | uuid | no |  |
| `changed_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (changed_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.case_links</code> - table, 0 rows, 10 columns</summary>

The index of case links (links.py). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `artifact_id` | uuid | no |  |
| `target_family_id` | uuid | yes |  |
| `knowledge_case_id` | uuid | yes |  |
| `link_type` | character varying(32) | no |  |
| `reason` | text | no |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (artifact_id) REFERENCES artifacts(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (knowledge_case_id) REFERENCES cases(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (target_family_id) REFERENCES case_families(id)`

</details>

<details>
<summary><code>public.investigation_tasks</code> - table, 0 rows, 11 columns</summary>

A task on a case's board. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `display_id` | character varying(32) | no |  |
| `title` | character varying(300) | no |  |
| `description` | text | yes |  |
| `assignee_id` | uuid | yes |  |
| `due_at` | timestamp with time zone | yes |  |
| `status` | character varying(16) | no |  |
| `version` | integer | no |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (assignee_id) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (created_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.task_events</code> - table, 0 rows, 8 columns</summary>

Every change of a task (created, status, assignee). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `task_id` | uuid | no |  |
| `field` | character varying(16) | no |  |
| `old_value` | character varying(64) | yes |  |
| `new_value` | character varying(64) | yes |  |
| `actor_id` | uuid | no |  |
| `reason` | text | yes |  |
| `at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (task_id) REFERENCES investigation_tasks(id)`

</details>

<details>
<summary><code>public.comments</code> - table, 0 rows, 8 columns</summary>

A comment on a case, an exhibit, a note or a task. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `target_type` | character varying(16) | no |  |
| `target_id` | character varying(64) | no |  |
| `author_id` | uuid | no |  |
| `body` | text | no |  |
| `created_at` | timestamp with time zone | no |  |
| `replaces_comment_id` | uuid | yes |  |

Foreign keys:

- `FOREIGN KEY (author_id) REFERENCES users(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (replaces_comment_id) REFERENCES comments(id)`

</details>

<details>
<summary><code>public.notifications</code> - table, 18 rows, 7 columns</summary>

A notice for one user. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `user_id` | uuid | no |  |
| `kind` | character varying(48) | no |  |
| `case_family_id` | uuid | yes |  |
| `payload` | jsonb | no |  |
| `created_at` | timestamp with time zone | no |  |
| `read_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_messages</code> - table, 2 rows, 6 columns</summary>

A message between people on a case's team: to the whole team (recipient empty) or privately to one member.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_family_id` | uuid | no |  |
| `sender_id` | uuid | no |  |
| `recipient_id` | uuid | yes |  |
| `body` | text | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (recipient_id) REFERENCES users(id)`
- `FOREIGN KEY (sender_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.case_chat_reads</code> - table, 2 rows, 6 columns</summary>

How far one person has read one conversation of one case ("group" or the other person's id)

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `user_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `thread` | character varying(40) | no |  |
| `last_read_id` | bigint | no |  |
| `updated_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.artifacts</code> - table, 15 rows, 16 columns</summary>

A note, analysis, summary… as a whole, in one folder of the case; its content is in its versions. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `display_id` | character varying(32) | no |  |
| `artifact_type` | character varying(32) | no |  |
| `title` | character varying(300) | no |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |
| `sealed` | boolean | no |  |
| `sealed_reason` | text | yes |  |
| `sealed_by` | uuid | yes |  |
| `sealed_at` | timestamp with time zone | yes |  |
| `folder_id` | uuid | no |  |
| `status` | character varying(16) | no |  |
| `withdrawn_reason` | text | yes |  |
| `withdrawn_by` | uuid | yes |  |
| `withdrawn_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (folder_id) REFERENCES case_folders(id)`
- `FOREIGN KEY (sealed_by) REFERENCES users(id)`
- `FOREIGN KEY (withdrawn_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.artifact_versions</code> - table, 15 rows, 9 columns</summary>

One version of an artifact. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `artifact_id` | uuid | no |  |
| `version_number` | integer | no |  |
| `content` | jsonb | no |  |
| `content_sha256` | character varying(64) | no |  |
| `derived_from` | jsonb | no |  |
| `author_id` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |
| `change_note` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (artifact_id) REFERENCES artifacts(id)`
- `FOREIGN KEY (author_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.evidence_items</code> - table, 1 rows, 24 columns</summary>

An original exhibit, in one folder of the case. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_family_id` | uuid | no |  |
| `display_id` | character varying(32) | no |  |
| `title` | character varying(300) | no |  |
| `evidence_type` | character varying(64) | no |  |
| `category` | character varying(16) | no |  |
| `classification` | character varying(16) | no |  |
| `description` | text | yes |  |
| `source` | character varying(300) | yes |  |
| `collected_at` | timestamp with time zone | yes |  |
| `collected_tz` | character varying(6) | yes |  |
| `collected_by` | character varying(200) | yes |  |
| `collection_authority` | character varying(300) | yes |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |
| `sealed` | boolean | no |  |
| `sealed_reason` | text | yes |  |
| `sealed_by` | uuid | yes |  |
| `sealed_at` | timestamp with time zone | yes |  |
| `folder_id` | uuid | no |  |
| `status` | character varying(16) | no |  |
| `withdrawn_reason` | text | yes |  |
| `withdrawn_by` | uuid | yes |  |
| `withdrawn_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (folder_id) REFERENCES case_folders(id)`
- `FOREIGN KEY (sealed_by) REFERENCES users(id)`
- `FOREIGN KEY (withdrawn_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.evidence_versions</code> - table, 1 rows, 12 columns</summary>

The original version of an exhibit: exactly one per item. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `evidence_item_id` | uuid | no |  |
| `version_number` | integer | no |  |
| `object_sha256` | character varying(64) | no |  |
| `original_filename` | character varying(255) | no |  |
| `display_filename` | character varying(255) | no |  |
| `mime_type` | character varying(100) | no |  |
| `declared_mime_type` | character varying(100) | yes |  |
| `size_bytes` | bigint | no |  |
| `active_content` | boolean | no |  |
| `uploaded_by` | uuid | no |  |
| `uploaded_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (evidence_item_id) REFERENCES evidence_items(id)`
- `FOREIGN KEY (object_sha256) REFERENCES evidence_objects(sha256)`
- `FOREIGN KEY (uploaded_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.evidence_objects</code> - table, 1 rows, 6 columns</summary>

The bytes of a file, stored once per SHA-256 in the write-once evidence store (storage.py). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `sha256` | character varying(64) | no | PK |
| `size_bytes` | bigint | no |  |
| `mime_type` | character varying(100) | no |  |
| `storage_backend` | character varying(16) | no |  |
| `storage_key` | character varying(300) | no |  |
| `stored_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>public.evidence_source_references</code> - table, 0 rows, 8 columns</summary>

Where an exhibit came from in another system (provenance). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `evidence_version_id` | uuid | no |  |
| `source_system` | character varying(100) | no |  |
| `source_record_id` | character varying(200) | yes |  |
| `source_hash` | character varying(128) | yes |  |
| `original_reference` | text | yes |  |
| `imported_by` | uuid | no |  |
| `imported_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (evidence_version_id) REFERENCES evidence_versions(id)`
- `FOREIGN KEY (imported_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.evidence_integrity_checks</code> - table, 6 rows, 8 columns</summary>

A re-computation of a stored file's SHA-256. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `object_sha256` | character varying(64) | no |  |
| `evidence_item_id` | uuid | yes |  |
| `checked_at` | timestamp with time zone | no |  |
| `checked_by` | uuid | yes |  |
| `trigger` | character varying(16) | no |  |
| `result` | character varying(16) | no |  |
| `computed_sha256` | character varying(64) | yes |  |

Foreign keys:

- `FOREIGN KEY (checked_by) REFERENCES users(id)`
- `FOREIGN KEY (evidence_item_id) REFERENCES evidence_items(id)`
- `FOREIGN KEY (object_sha256) REFERENCES evidence_objects(sha256)`

</details>

<details>
<summary><code>public.chain_of_custody_events</code> - table, 2 rows, 19 columns</summary>

One event in an exhibit's chain of custody. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `evidence_item_id` | uuid | no |  |
| `evidence_version_id` | uuid | no |  |
| `event_type` | character varying(16) | no |  |
| `actor_id` | uuid | no |  |
| `from_custodian_id` | uuid | yes |  |
| `from_custodian_name` | character varying(200) | yes |  |
| `to_custodian_id` | uuid | yes |  |
| `to_custodian_name` | character varying(200) | yes |  |
| `occurred_at` | timestamp with time zone | no |  |
| `occurred_tz` | character varying(6) | yes |  |
| `recorded_at` | timestamp with time zone | no |  |
| `reason` | text | yes |  |
| `method` | character varying(100) | yes |  |
| `verification_sha256` | character varying(64) | yes |  |
| `related_event_id` | bigint | yes |  |
| `authorization_ref` | character varying(200) | yes |  |
| `token_id` | character varying(64) | yes |  |
| `details` | jsonb | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (evidence_item_id) REFERENCES evidence_items(id)`
- `FOREIGN KEY (evidence_version_id) REFERENCES evidence_versions(id)`
- `FOREIGN KEY (from_custodian_id) REFERENCES users(id)`
- `FOREIGN KEY (related_event_id) REFERENCES chain_of_custody_events(id)`
- `FOREIGN KEY (to_custodian_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.report_exports</code> - table, 1 rows, 17 columns</summary>

A PDF report generated for a case as of one history entry: the file's SHA-256 and where it is kept. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `artifact_id` | uuid | no |  |
| `artifact_version_id` | uuid | no |  |
| `report_type` | character varying(32) | no |  |
| `purpose` | text | no |  |
| `file_format` | character varying(8) | no |  |
| `sha256` | character varying(64) | no |  |
| `size_bytes` | bigint | no |  |
| `page_count` | integer | no |  |
| `storage_backend` | character varying(16) | no |  |
| `storage_key` | character varying(300) | no |  |
| `withheld_entries` | integer | no |  |
| `generated_by` | uuid | no |  |
| `generated_at` | timestamp with time zone | no |  |
| `subject_entry_seq` | integer | no |  |

Foreign keys:

- `FOREIGN KEY (artifact_id) REFERENCES artifacts(id)`
- `FOREIGN KEY (artifact_version_id) REFERENCES artifact_versions(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (generated_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.report_verifications</code> - table, 17 rows, 7 columns</summary>

A check of a report file against its recorded hash: the stored copy, or a copy someone submitted. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `report_export_id` | uuid | yes |  |
| `method` | character varying(16) | no |  |
| `result` | character varying(16) | no |  |
| `computed_sha256` | character varying(64) | yes |  |
| `checked_by` | uuid | yes |  |
| `checked_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (checked_by) REFERENCES users(id)`
- `FOREIGN KEY (report_export_id) REFERENCES report_exports(id)`

</details>

<details>
<summary><code>public.report_downloads</code> - table, 1 rows, 6 columns</summary>

A report file handed out through a one-time link: the export log. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `report_export_id` | uuid | no |  |
| `token_id` | character varying(64) | no |  |
| `downloaded_by` | uuid | no |  |
| `downloaded_at` | timestamp with time zone | no |  |
| `verified_sha256` | character varying(64) | yes |  |

Foreign keys:

- `FOREIGN KEY (downloaded_by) REFERENCES users(id)`
- `FOREIGN KEY (report_export_id) REFERENCES report_exports(id)`

</details>

<details>
<summary><code>public.audit_events</code> - table, 3,117 rows, 13 columns</summary>

Who did what, when.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `occurred_at` | timestamp with time zone | no |  |
| `user_id` | uuid | yes |  |
| `username` | character varying(64) | yes |  |
| `action` | character varying(64) | no |  |
| `outcome` | character varying(16) | no |  |
| `target_type` | character varying(32) | yes |  |
| `target_id` | character varying(128) | yes |  |
| `details` | jsonb | no |  |
| `client_ip` | character varying(64) | yes |  |
| `chain_seq` | bigint | yes |  |
| `prev_hash` | character varying(64) | yes |  |
| `hash` | character varying(64) | yes |  |

</details>

<details>
<summary><code>public.audit_checkpoints</code> - table, 10 rows, 10 columns</summary>

A signed record of the audit chain at one point, also kept as a file in the write-once store. Append-only: rows are never edited or deleted.

Personal or sensitive columns: `signature`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `chain_seq` | bigint | no |  |
| `chain_hash` | character varying(64) | no |  |
| `signature` | character varying(64) | no |  |
| `key_id` | character varying(16) | no |  |
| `reason` | character varying(16) | no |  |
| `stored_sha256` | character varying(64) | no |  |
| `storage_key` | character varying(300) | no |  |
| `created_by` | uuid | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.job_runs</code> - table, 33 rows, 7 columns</summary>

One run of a scheduled job of the worker (scripts/worker.py), or of the same check started by hand. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `job` | character varying(32) | no |  |
| `started_at` | timestamp with time zone | no |  |
| `finished_at` | timestamp with time zone | no |  |
| `status` | character varying(16) | no |  |
| `summary` | jsonb | no |  |
| `started_by` | uuid | yes |  |

Foreign keys:

- `FOREIGN KEY (started_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.legal_holds</code> - table, 0 rows, 10 columns</summary>

A legal hold on a case: while it is active, the case can't be archived and no retention decision can be approved. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `reason` | text | no |  |
| `authority_ref` | character varying(300) | yes |  |
| `placed_by` | uuid | no |  |
| `placed_at` | timestamp with time zone | no |  |
| `released_by` | uuid | yes |  |
| `released_at` | timestamp with time zone | yes |  |
| `release_reason` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (placed_by) REFERENCES users(id)`
- `FOREIGN KEY (released_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.retention_policies</code> - table, 0 rows, 11 columns</summary>

How long closed cases are kept before their retention is reviewed. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `code` | character varying(64) | no |  |
| `name` | character varying(200) | no |  |
| `description` | text | yes |  |
| `review_after_years` | integer | no |  |
| `case_types` | jsonb | no |  |
| `legal_basis` | text | no |  |
| `status` | character varying(16) | no |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.retention_decisions</code> - table, 0 rows, 14 columns</summary>

A formal retention decision about one case: proposed by one person, decided by another (two-person rule). Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `policy_id` | uuid | yes |  |
| `action` | character varying(16) | no |  |
| `reason` | text | no |  |
| `review_on` | date | yes |  |
| `transfer_to` | character varying(300) | yes |  |
| `proposed_by` | uuid | no |  |
| `proposed_at` | timestamp with time zone | no |  |
| `status` | character varying(16) | no |  |
| `decided_by` | uuid | yes |  |
| `decided_at` | timestamp with time zone | yes |  |
| `decision_note` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (decided_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (policy_id) REFERENCES retention_policies(id)`
- `FOREIGN KEY (proposed_by) REFERENCES users(id)`

</details>

<details>
<summary><code>public.integration_sources</code> - table, 1 rows, 17 columns</summary>

An outside system allowed to add findings to cases (Log Analyzer, CDR/IPDR, OSINT, alerts…), with its access policy. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `code` | character varying(64) | no |  |
| `name` | character varying(200) | no |  |
| `kind` | character varying(32) | no |  |
| `description` | text | yes |  |
| `legal_basis` | text | yes |  |
| `allowed_item_types` | jsonb | no |  |
| `authority_required_for` | jsonb | no |  |
| `min_case_classification` | character varying(16) | no |  |
| `fictional` | boolean | no |  |
| `status` | character varying(16) | no |  |
| `key_hash` | character varying(64) | no |  |
| `key_prefix` | character varying(16) | no |  |
| `key_issued_at` | timestamp with time zone | no |  |
| `created_by` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (created_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.integration_source_events</code> - table, 1 rows, 7 columns</summary>

A change to an integration source: registered, disabled, enabled, key rotated. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `source_id` | uuid | no |  |
| `event_type` | character varying(16) | no |  |
| `actor_id` | uuid | no |  |
| `reason` | text | yes |  |
| `key_prefix` | character varying(16) | yes |  |
| `occurred_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (actor_id) REFERENCES users(id)`
- `FOREIGN KEY (source_id) REFERENCES integration_sources(id)`

</details>

<details>
<summary><code>public.integration_imports</code> - table, 0 rows, 17 columns</summary>

One finding received from an outside system and added to a case: its provenance. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `organization_id` | uuid | no |  |
| `source_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `artifact_id` | uuid | no |  |
| `artifact_version_id` | uuid | no |  |
| `item_type` | character varying(16) | no |  |
| `source_record_id` | character varying(200) | no |  |
| `source_hash` | character varying(140) | no |  |
| `payload_ref` | character varying(500) | yes |  |
| `authority_ref` | character varying(300) | yes |  |
| `observed_at` | timestamp with time zone | yes |  |
| `observed_tz` | character varying(6) | yes |  |
| `observed_until` | timestamp with time zone | yes |  |
| `key_prefix` | character varying(16) | yes |  |
| `imported_by` | uuid | no |  |
| `imported_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (artifact_id) REFERENCES artifacts(id)`
- `FOREIGN KEY (artifact_version_id) REFERENCES artifact_versions(id)`
- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (imported_by) REFERENCES users(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`
- `FOREIGN KEY (source_id) REFERENCES integration_sources(id)`

</details>

<details>
<summary><code>public.integration_indicators</code> - table, 0 rows, 7 columns</summary>

An identifier named by an imported finding (IP, domain, phone, IMEI, IMSI…), to match it across cases. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `import_id` | uuid | no |  |
| `organization_id` | uuid | no |  |
| `case_family_id` | uuid | no |  |
| `indicator_type` | character varying(16) | no |  |
| `value` | character varying(300) | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_family_id) REFERENCES case_families(id)`
- `FOREIGN KEY (import_id) REFERENCES integration_imports(id)`
- `FOREIGN KEY (organization_id) REFERENCES organizations(id)`

</details>

<details>
<summary><code>public.object_texts</code> - table, 14 rows, 12 columns</summary>

The text of one content, read once (Case Intelligence's index). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `source_kind` | character varying(16) | no | PK |
| `sha256` | character varying(64) | no | PK |
| `status` | character varying(16) | no |  |
| `mime_type` | character varying(100) | yes |  |
| `extractor` | character varying(64) | yes |  |
| `page_count` | integer | yes |  |
| `char_count` | integer | no |  |
| `chunk_count` | integer | no |  |
| `scanned_pages` | jsonb | no |  |
| `provisions` | jsonb | no |  |
| `warnings` | jsonb | no |  |
| `processed_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>public.object_pages</code> - table, 14 rows, 7 columns</summary>

The cleaned text of one page (timelines and citations read it). Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `source_kind` | character varying(16) | no |  |
| `sha256` | character varying(64) | no |  |
| `page_index` | integer | no |  |
| `page_number` | integer | yes |  |
| `text` | text | no |  |
| `needs_ocr` | boolean | no |  |

Foreign keys:

- `FOREIGN KEY (source_kind, sha256) REFERENCES object_texts(source_kind, sha256)`

</details>

<details>
<summary><code>public.object_chunks</code> - table, 8 rows, 11 columns</summary>

A passage, the unit of search inside a case. Only its status fields can change.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `source_kind` | character varying(16) | no |  |
| `sha256` | character varying(64) | no |  |
| `chunk_index` | integer | no |  |
| `page_start` | integer | yes |  |
| `page_end` | integer | yes |  |
| `text` | text | no |  |
| `word_count` | integer | no |  |
| `search_vector` | tsvector | no |  |
| `embedding` | vector(384) | yes |  |
| `embedding_model` | character varying(128) | yes |  |

Foreign keys:

- `FOREIGN KEY (source_kind, sha256) REFERENCES object_texts(source_kind, sha256)`

</details>

<details>
<summary><code>public.cases</code> - table, 100 rows, 27 columns</summary>

The historical case library searched by Similar-case search: Indian Supreme Court judgments (see docs/DATASET.md) with title, category, court, status, summary, outcome, dates, parties, officials and the search vector. Imported, not created by investigators.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `display_id` | character varying(64) | no |  |
| `source_system` | character varying(64) | no |  |
| `source_record_id` | character varying(256) | no |  |
| `reference_numbers` | jsonb | no |  |
| `provenance` | jsonb | no |  |
| `last_ingestion_run_id` | uuid | yes |  |
| `title` | text | yes |  |
| `category` | text | yes |  |
| `court_or_agency` | text | yes |  |
| `status` | text | yes |  |
| `summary` | text | yes |  |
| `outcome` | text | yes |  |
| `outcome_source_field` | text | yes |  |
| `outcome_date` | date | yes |  |
| `primary_date` | date | yes |  |
| `primary_date_kind` | character varying(64) | yes |  |
| `dates` | jsonb | no |  |
| `parties` | jsonb | no |  |
| `officials` | jsonb | no |  |
| `source_extra` | jsonb | no |  |
| `sensitivity` | character varying(16) | no |  |
| `processing_status` | character varying(32) | no |  |
| `missing_fields` | jsonb | no |  |
| `warnings` | jsonb | no |  |
| `created_at` | timestamp with time zone | no |  |
| `updated_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (last_ingestion_run_id) REFERENCES ingestion_runs(id) ON DELETE SET NULL`

</details>

<details>
<summary><code>public.case_documents</code> - table, 100 rows, 17 columns</summary>

A source file belonging to a case (e.g. a judgment PDF)

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_id` | uuid | no |  |
| `doc_type` | character varying(64) | no |  |
| `title` | text | yes |  |
| `language` | character varying(16) | yes |  |
| `doc_date` | date | yes |  |
| `source_uri` | text | no |  |
| `local_path` | text | yes |  |
| `mime_type` | character varying(128) | yes |  |
| `sha256` | character varying(64) | yes |  |
| `page_count` | integer | yes |  |
| `extraction_status` | character varying(32) | no |  |
| `extraction_warnings` | jsonb | no |  |
| `created_at` | timestamp with time zone | no |  |
| `updated_at` | timestamp with time zone | no |  |
| `extractor` | character varying(64) | yes |  |
| `extracted_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.document_pages</code> - table, 838 rows, 6 columns</summary>

Cleaned text of one page, kept so pages can be shown and cited without re-reading the file.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `document_id` | uuid | no |  |
| `page_number` | integer | yes |  |
| `text` | text | no |  |
| `char_count` | integer | no |  |
| `needs_ocr` | boolean | no |  |

Foreign keys:

- `FOREIGN KEY (document_id) REFERENCES case_documents(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.document_chunks</code> - table, 1,240 rows, 12 columns</summary>

A passage of document text: the unit that keyword and semantic search work on.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `document_id` | uuid | no |  |
| `case_id` | uuid | no |  |
| `chunk_index` | integer | no |  |
| `page_start` | integer | yes |  |
| `page_end` | integer | yes |  |
| `text` | text | no |  |
| `word_count` | integer | no |  |
| `search_vector` | tsvector | no |  |
| `embedding` | vector(384) | yes |  |
| `embedding_model` | character varying(128) | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (document_id) REFERENCES case_documents(id) ON DELETE CASCADE`
- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.document_provisions</code> - table, 253 rows, 10 columns</summary>

A statutory provision cited in a document, found automatically (see app/explain/provisions.py)

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `document_id` | uuid | no |  |
| `case_id` | uuid | no |  |
| `provision_key` | character varying(200) | no |  |
| `label` | text | no |  |
| `act` | text | no |  |
| `kind` | character varying(16) | no |  |
| `number` | character varying(32) | no |  |
| `mention_count` | integer | no |  |
| `pages` | jsonb | no |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`
- `FOREIGN KEY (document_id) REFERENCES case_documents(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.case_events</code> - table, 623 rows, 11 columns</summary>

One entry on a case timeline, always linked back to where it came from.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_id` | uuid | no |  |
| `event_date` | date | yes |  |
| `date_text` | text | yes |  |
| `description` | text | no |  |
| `document_id` | uuid | yes |  |
| `page_number` | integer | yes |  |
| `source_excerpt` | text | yes |  |
| `extraction_method` | character varying(32) | no |  |
| `created_at` | timestamp with time zone | no |  |
| `event_type` | character varying(32) | no |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`
- `FOREIGN KEY (document_id) REFERENCES case_documents(id) ON DELETE SET NULL`

</details>

<details>
<summary><code>public.case_entities</code> - table, 89 rows, 7 columns</summary>

A named thing a document mentions (for now: courts and tribunals), found automatically.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `document_id` | uuid | no |  |
| `case_id` | uuid | no |  |
| `kind` | character varying(32) | no |  |
| `value` | text | no |  |
| `mentions` | integer | no |  |
| `pages` | jsonb | no |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cases(id) ON DELETE CASCADE`
- `FOREIGN KEY (document_id) REFERENCES case_documents(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.ingestion_runs</code> - table, 1 rows, 9 columns</summary>

One execution of an import, for provenance ("which run brought this record in?")

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `source_system` | character varying(64) | no |  |
| `connector_version` | character varying(32) | no |  |
| `status` | character varying(16) | no |  |
| `parameters` | jsonb | no |  |
| `stats` | jsonb | no |  |
| `error_summary` | text | yes |  |
| `started_at` | timestamp with time zone | no |  |
| `finished_at` | timestamp with time zone | yes |  |

</details>

<details>
<summary><code>public.uploads</code> - table, 0 rows, 11 columns</summary>

A new case document uploaded to find similar historical cases.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `original_filename` | text | no |  |
| `stored_path` | text | no |  |
| `sha256` | character varying(64) | no |  |
| `mime_type` | character varying(128) | no |  |
| `size_bytes` | integer | no |  |
| `page_count` | integer | yes |  |
| `provisions` | jsonb | no |  |
| `warnings` | jsonb | no |  |
| `owner_id` | character varying(128) | yes |  |
| `created_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>public.upload_chunks</code> - table, 0 rows, 9 columns</summary>

Passages of an uploaded document (page range, text, word count, embedding) used to find similar historical cases. Empty: no upload pending.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `upload_id` | uuid | no |  |
| `chunk_index` | integer | no |  |
| `page_start` | integer | yes |  |
| `page_end` | integer | yes |  |
| `text` | text | no |  |
| `word_count` | integer | no |  |
| `embedding` | vector(384) | yes |  |
| `embedding_model` | character varying(128) | yes |  |

Foreign keys:

- `FOREIGN KEY (upload_id) REFERENCES uploads(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>public.idempotency_keys</code> - table, 12 rows, 8 columns</summary>

The first answer to a create request sent with an Idempotency-Key, so a repeat returns it instead of a duplicate. Append-only: rows are never edited or deleted.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `user_id` | uuid | no |  |
| `key` | character varying(100) | no |  |
| `endpoint` | character varying(200) | no |  |
| `request_hash` | character varying(64) | no |  |
| `status_code` | integer | no |  |
| `response` | jsonb | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (user_id) REFERENCES users(id)`

</details>

<details>
<summary><code>public.alembic_version</code> - table, 1 rows, 1 columns</summary>

Alembic marker: which revision of the main migration chain (`backend/alembic`) is applied.

| Column | Type | Null | Key |
|---|---|---|---|
| `version_num` | character varying(32) | no | PK |

</details>

<details>
<summary><code>public.spatial_ref_sys</code> - table, 8,500 rows, 5 columns</summary>

PostGIS reference table of coordinate systems (about 8,500 standard entries). System data, not Knight Hawk data.

| Column | Type | Null | Key |
|---|---|---|---|
| `srid` | integer | no | PK |
| `auth_name` | character varying(256) | yes |  |
| `auth_srid` | integer | yes |  |
| `srtext` | character varying(2048) | yes |  |
| `proj4text` | character varying(2048) | yes |  |

</details>

<details>
<summary><code>public.geometry_columns</code> - view, view rows, 7 columns</summary>

VIEW from PostGIS: lists geometry columns. System object.

| Column | Type | Null | Key |
|---|---|---|---|
| `f_table_catalog` | character varying(256) | yes |  |
| `f_table_schema` | name | yes |  |
| `f_table_name` | name | yes |  |
| `f_geometry_column` | name | yes |  |
| `coord_dimension` | integer | yes |  |
| `srid` | integer | yes |  |
| `type` | character varying(30) | yes |  |

</details>

<details>
<summary><code>public.geography_columns</code> - view, view rows, 7 columns</summary>

VIEW from PostGIS: lists geography columns. System object.

| Column | Type | Null | Key |
|---|---|---|---|
| `f_table_catalog` | name | yes |  |
| `f_table_schema` | name | yes |  |
| `f_table_name` | name | yes |  |
| `f_geography_column` | name | yes |  |
| `coord_dimension` | integer | yes |  |
| `srid` | integer | yes |  |
| `type` | text | yes |  |

</details>


### 6.2 Schema `cdr`

<details>
<summary><code>cdr.import_batches</code> - table, 9 rows, 19 columns</summary>

One CDR import run: case, status, file and row counts (accepted, rejected, duplicate), operator, timezone, date range, who and when.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_id` | text | no |  |
| `status` | text | no |  |
| `file_count` | integer | no |  |
| `total_rows` | integer | no |  |
| `accepted_rows` | integer | no |  |
| `rejected_rows` | integer | no |  |
| `duplicate_rows` | integer | no |  |
| `created_by` | text | yes |  |
| `created_at` | timestamp with time zone | no |  |
| `started_at` | timestamp with time zone | yes |  |
| `completed_at` | timestamp with time zone | yes |  |
| `notes` | text | yes |  |
| `operator` | text | yes |  |
| `format_override` | text | yes |  |
| `source_timezone` | text | yes |  |
| `date_from` | date | yes |  |
| `date_to` | date | yes |  |
| `date_range_mode` | text | yes |  |

</details>

<details>
<summary><code>cdr.source_files</code> - table, 9 rows, 25 columns</summary>

Each uploaded CDR file: name, format, media type, size, SHA-256, storage key, who received it and when, status, parse options, and row counts.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `import_id` | uuid | no |  |
| `case_id` | text | no |  |
| `original_filename` | text | no |  |
| `file_format` | text | no |  |
| `declared_media_type` | text | yes |  |
| `detected_media_type` | text | yes |  |
| `size_bytes` | bigint | no |  |
| `sha256` | text | no |  |
| `storage_key` | text | no |  |
| `received_at` | timestamp with time zone | no |  |
| `received_by` | text | yes |  |
| `status` | text | no |  |
| `parse_options` | jsonb | yes |  |
| `source_timezone` | text | yes |  |
| `total_rows` | integer | no |  |
| `accepted_rows` | integer | no |  |
| `rejected_rows` | integer | no |  |
| `duplicate_rows` | integer | no |  |
| `duplicate_of_file_id` | uuid | yes |  |
| `error_code` | text | yes |  |
| `error_message` | text | yes |  |
| `processing_started_at` | timestamp with time zone | yes |  |
| `processing_completed_at` | timestamp with time zone | yes |  |
| `declared_operator` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (duplicate_of_file_id) REFERENCES cdr.source_files(id) ON DELETE RESTRICT`
- `FOREIGN KEY (import_id, case_id) REFERENCES cdr.import_batches(id, case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.evidence_blob</code> - table, 6 rows, 5 columns</summary>

Copies of uploaded CDR source files kept inside the database (storage key, SHA-256, size, number of chunks), so evidence survives a lost disk.

| Column | Type | Null | Key |
|---|---|---|---|
| `storage_key` | text | no | PK |
| `sha256` | character(64) | no |  |
| `size_bytes` | bigint | no |  |
| `chunk_count` | integer | no |  |
| `stored_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>cdr.evidence_blob_chunk</code> - table, 6 rows, 3 columns</summary>

The binary chunks of each `evidence_blob` (storage key, sequence number, data).

| Column | Type | Null | Key |
|---|---|---|---|
| `storage_key` | text | no | PK |
| `seq` | integer | no | PK |
| `data` | bytea | no |  |

</details>

<details>
<summary><code>cdr.evidence_withdrawal</code> - table, 0 rows, 5 columns</summary>

A source file withdrawn from a case (reason, who, when). The file is kept; its records are no longer used.

| Column | Type | Null | Key |
|---|---|---|---|
| `source_file_id` | uuid | no | PK |
| `case_id` | text | no |  |
| `reason` | text | no |  |
| `withdrawn_by` | text | no |  |
| `withdrawn_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>cdr.validation_errors</code> - table, 15 rows, 13 columns</summary>

A row-level problem found while importing CDR records (row, field, source value, error code, severity, message).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_id` | text | no |  |
| `import_id` | uuid | no |  |
| `source_file_id` | uuid | no |  |
| `source_row_number` | integer | yes |  |
| `cdr_record_id` | uuid | yes |  |
| `field_name` | text | yes |  |
| `source_column` | text | yes |  |
| `source_value` | text | yes |  |
| `error_code` | text | no |  |
| `severity` | text | no |  |
| `message` | text | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (cdr_record_id) REFERENCES cdr.cdr_records(id) ON DELETE RESTRICT`
- `FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES cdr.source_files(id, import_id, case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.duplicate_detections</code> - table, 52 rows, 13 columns</summary>

Each duplicate found during an import (duplicate file, or duplicate record within or across files) and what was done about it.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_id` | text | no |  |
| `import_id` | uuid | no |  |
| `source_file_id` | uuid | no |  |
| `duplicate_type` | text | no |  |
| `source_row_number` | integer | yes |  |
| `cdr_record_id` | uuid | yes |  |
| `matched_source_file_id` | uuid | yes |  |
| `matched_cdr_record_id` | uuid | yes |  |
| `match_basis` | text | no |  |
| `match_value` | text | no |  |
| `action_taken` | text | no |  |
| `detected_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (cdr_record_id) REFERENCES cdr.cdr_records(id) ON DELETE RESTRICT`
- `FOREIGN KEY (matched_cdr_record_id) REFERENCES cdr.cdr_records(id) ON DELETE RESTRICT`
- `FOREIGN KEY (matched_source_file_id) REFERENCES cdr.source_files(id) ON DELETE RESTRICT`
- `FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES cdr.source_files(id, import_id, case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.record_identities</code> - table, 279 rows, 5 columns</summary>

Identity of each stored record per case (its fingerprint) so a re-uploaded record is recognised as a duplicate.

| Column | Type | Null | Key |
|---|---|---|---|
| `case_id` | text | no | PK |
| `record_fingerprint` | text | no | PK |
| `cdr_record_id` | uuid | no |  |
| `import_id` | uuid | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (cdr_record_id) REFERENCES cdr.cdr_records(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED`

</details>

<details>
<summary><code>cdr.cdr_records</code> - table, 279 rows, 32 columns</summary>

The parsed call detail records: one row per call, SMS or data event (A party, B party, time, duration, call type, IMEI, IMSI, tower, LAC, operator), tied to its source file and row.

Personal or sensitive columns: `a_party`, `b_party`, `imei`, `imsi`, `a_party_canonical`, `b_party_canonical`, `msisdn_rule_version`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `source_file_id` | uuid | no |  |
| `source_row_number` | integer | no |  |
| `source_values` | jsonb | no |  |
| `record_fingerprint` | text | no |  |
| `created_at` | timestamp with time zone | no |  |
| `record_id` | text | yes |  |
| `case_id` | text | no |  |
| `import_id` | uuid | no |  |
| `a_party` | text | yes |  |
| `b_party` | text | yes |  |
| `timestamp` | timestamp without time zone | yes |  |
| `duration_seconds` | integer | yes |  |
| `call_type` | text | yes |  |
| `imei` | text | yes |  |
| `imsi` | text | yes |  |
| `tower_id` | text | yes |  |
| `lac` | text | yes |  |
| `operator` | text | yes |  |
| `network_type` | text | yes |  |
| `source_file` | text | yes |  |
| `timestamp_utc` | timestamp with time zone | yes |  |
| `timestamp_utc_offset_minutes` | integer | yes |  |
| `timestamp_tz_source` | text | yes |  |
| `call_direction` | text | yes |  |
| `service_type` | text | yes |  |
| `date_range_status` | text | yes |  |
| `network_generation` | text | yes |  |
| `timestamp_timezone` | text | yes |  |
| `a_party_canonical` | text | yes |  |
| `b_party_canonical` | text | yes |  |
| `msisdn_rule_version` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES cdr.source_files(id, import_id, case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.cdr_records_v1</code> - view, view rows, 35 columns</summary>

VIEW. The stable, versioned contract view over `cdr_records` that the analysis code reads (UTC and local times, durations, source references).

Personal or sensitive columns: `a_party`, `b_party`, `a_party_raw`, `b_party_raw`, `msisdn_rule_version`, `imei`, `imsi`.

| Column | Type | Null | Key |
|---|---|---|---|
| `schema_version` | text | yes |  |
| `record_id` | uuid | yes |  |
| `source_record_ref` | text | yes |  |
| `case_id` | text | yes |  |
| `import_id` | uuid | yes |  |
| `source_file_id` | uuid | yes |  |
| `source_row_number` | integer | yes |  |
| `source_file_name` | text | yes |  |
| `record_fingerprint` | text | yes |  |
| `ingested_at` | timestamp with time zone | yes |  |
| `event_start_utc` | timestamp with time zone | yes |  |
| `event_start_local` | timestamp without time zone | yes |  |
| `event_start_offset_minutes` | integer | yes |  |
| `event_start_tz_source` | text | yes |  |
| `event_end_utc` | timestamp with time zone | yes |  |
| `duration_seconds` | integer | yes |  |
| `call_type_raw` | text | yes |  |
| `direction` | text | yes |  |
| `service_type` | text | yes |  |
| `a_party` | text | yes |  |
| `b_party` | text | yes |  |
| `a_party_raw` | text | yes |  |
| `b_party_raw` | text | yes |  |
| `msisdn_rule_version` | text | yes |  |
| `imei` | text | yes |  |
| `imsi` | text | yes |  |
| `cell_raw` | text | yes |  |
| `area_code_raw` | text | yes |  |
| `mcc` | text | yes |  |
| `mnc` | text | yes |  |
| `network_type_raw` | text | yes |  |
| `network_generation` | text | yes |  |
| `operator_raw` | text | yes |  |
| `cell_attribution` | text | yes |  |
| `date_range_status` | text | yes |  |

</details>

<details>
<summary><code>cdr.source_files_v1</code> - view, view rows, 12 columns</summary>

VIEW. The stable, versioned contract view over `source_files` (evidence id, recorded SHA-256, status).

| Column | Type | Null | Key |
|---|---|---|---|
| `schema_version` | text | yes |  |
| `evidence_id` | uuid | yes |  |
| `case_id` | text | yes |  |
| `import_id` | uuid | yes |  |
| `original_filename` | text | yes |  |
| `recorded_sha256` | text | yes |  |
| `hash_algorithm` | text | yes |  |
| `size_bytes` | bigint | yes |  |
| `received_at` | timestamp with time zone | yes |  |
| `media_type` | text | yes |  |
| `status` | text | yes |  |
| `total_rows` | integer | yes |  |

</details>

<details>
<summary><code>cdr.custody_events_v1</code> - view, view rows, 14 columns</summary>

VIEW. The stable, versioned contract view over `custody_events` (public details only).

| Column | Type | Null | Key |
|---|---|---|---|
| `schema_version` | text | yes |  |
| `event_id` | uuid | yes |  |
| `source_file_id` | uuid | yes |  |
| `case_id` | text | yes |  |
| `import_id` | uuid | yes |  |
| `sequence_number` | integer | yes |  |
| `event_type` | text | yes |  |
| `occurred_at` | timestamp with time zone | yes |  |
| `actor_type` | text | yes |  |
| `actor_id` | text | yes |  |
| `sha256_observed` | text | yes |  |
| `previous_event_hash` | text | yes |  |
| `event_hash` | text | yes |  |
| `details_public` | jsonb | yes |  |

</details>

<details>
<summary><code>cdr.custody_events</code> - table, 99 rows, 13 columns</summary>

Hash-linked chain of custody of each uploaded source file (received, hashed, parsed, withdrawn...), per case and import.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `source_file_id` | uuid | no |  |
| `case_id` | text | no |  |
| `import_id` | uuid | yes |  |
| `sequence_number` | integer | no |  |
| `event_type` | text | no |  |
| `occurred_at` | timestamp with time zone | no |  |
| `actor_type` | text | no |  |
| `actor_id` | text | yes |  |
| `sha256_observed` | text | yes |  |
| `details` | jsonb | yes |  |
| `previous_event_hash` | text | yes |  |
| `event_hash` | text | no |  |

Foreign keys:

- `FOREIGN KEY (import_id, case_id) REFERENCES cdr.import_batches(id, case_id) ON DELETE RESTRICT`
- `FOREIGN KEY (source_file_id, case_id) REFERENCES cdr.source_files(id, case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.analysis_custody_events</code> - table, 767 rows, 15 columns</summary>

Hash-linked chain of custody for CDR analysis: every analysis action on a case (search, graph, report...) is chained to the previous one (`previous_event_hash`, `event_hash`) and points to its audit event.

| Column | Type | Null | Key |
|---|---|---|---|
| `custody_id` | bigint | no | PK |
| `case_id` | character varying(100) | no |  |
| `sequence_number` | integer | no |  |
| `occurred_at` | timestamp with time zone | no |  |
| `action_type` | character varying(80) | no |  |
| `analyst_id` | character varying(150) | no |  |
| `auth_mode` | character varying(30) | no |  |
| `resource` | character varying(255) | no |  |
| `parameters_sha256` | character(64) | no |  |
| `output_sha256` | character(64) | yes |  |
| `result_count` | integer | yes |  |
| `outcome` | character varying(30) | no |  |
| `audit_event_id` | bigint | yes |  |
| `previous_event_hash` | character(64) | yes |  |
| `event_hash` | character(64) | no |  |

</details>

<details>
<summary><code>cdr.audit_events</code> - table, 2,589 rows, 11 columns</summary>

Who did what, when.

| Column | Type | Null | Key |
|---|---|---|---|
| `event_id` | bigint | no | PK |
| `occurred_at` | timestamp with time zone | no |  |
| `analyst_id` | character varying(150) | no |  |
| `auth_mode` | character varying(30) | no |  |
| `case_id` | character varying(100) | yes |  |
| `action_type` | character varying(80) | no |  |
| `resource` | character varying(255) | no |  |
| `parameters` | jsonb | no |  |
| `result_count` | integer | yes |  |
| `outcome` | character varying(30) | no |  |
| `client_ip` | character varying(64) | yes |  |

</details>

<details>
<summary><code>cdr.number_label_events</code> - table, 6 rows, 8 columns</summary>

Append-only events giving a phone number a label in a case (for example suspect, victim), with a note and who set it.

| Column | Type | Null | Key |
|---|---|---|---|
| `label_event_id` | bigint | no | PK |
| `occurred_at` | timestamp with time zone | no |  |
| `case_id` | character varying(100) | no |  |
| `number` | character varying(40) | no |  |
| `label` | character varying(30) | yes |  |
| `note` | character varying(500) | yes |  |
| `set_by` | character varying(150) | no |  |
| `auth_mode` | character varying(30) | no |  |

</details>

<details>
<summary><code>cdr.analyst_note</code> - table, 0 rows, 6 columns</summary>

A free-text note an analyst attached to a location finding.

| Column | Type | Null | Key |
|---|---|---|---|
| `note_id` | uuid | no | PK |
| `case_id` | character varying(64) | no |  |
| `finding_id` | uuid | yes |  |
| `text` | text | no |  |
| `created_by` | character varying(64) | no |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (finding_id, case_id) REFERENCES cdr.location_finding(finding_id, case_id)`

</details>

<details>
<summary><code>cdr.case_registry</code> - table, 0 rows, 3 columns</summary>

Registry of case ids known to the CDR module. Empty in this database: cases come from the main application.

| Column | Type | Null | Key |
|---|---|---|---|
| `case_id` | text | no | PK |
| `created_by` | text | no |  |
| `created_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>cdr.case_access</code> - table, 0 rows, 4 columns</summary>

Which CDR users (subjects) were granted access to which case. Empty: access follows the main application's case teams.

| Column | Type | Null | Key |
|---|---|---|---|
| `case_id` | text | no | PK |
| `subject` | text | no | PK |
| `granted_by` | text | no |  |
| `granted_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES cdr.case_registry(case_id) ON DELETE RESTRICT`

</details>

<details>
<summary><code>cdr.cell_tower_version</code> - table, 10 rows, 50 columns</summary>

Cell tower master data, versioned: one row per version of a tower (network generation, MCC/MNC, area code, cell identity, site, latitude/longitude, address, district, validity, verification status). Used to place records on the map.

Personal or sensitive columns: `address`, `pincode`.

| Column | Type | Null | Key |
|---|---|---|---|
| `tower_version_id` | uuid | no | PK |
| `logical_key` | character varying(96) | no |  |
| `network_generation` | character varying(2) | no |  |
| `mcc` | character(3) | no |  |
| `mnc` | character varying(3) | no |  |
| `operator_code` | character varying(16) | yes |  |
| `area_code_type` | character varying(3) | no |  |
| `area_code` | integer | yes |  |
| `cell_id_kind` | character varying(8) | no |  |
| `cell_identity` | bigint | no |  |
| `site_id` | bigint | yes |  |
| `local_cell_id` | bigint | yes |  |
| `raw_identifier` | jsonb | no |  |
| `latitude` | numeric(9,6) | yes |  |
| `longitude` | numeric(9,6) | yes |  |
| `location` | geography(Point,4326) | yes |  |
| `coordinates_status` | character varying(16) | no |  |
| `address` | text | yes |  |
| `ward` | character varying(64) | yes |  |
| `municipality` | character varying(128) | yes |  |
| `district` | character varying(64) | yes |  |
| `province` | character varying(64) | yes |  |
| `area_label` | character varying(128) | yes |  |
| `site_name` | character varying(128) | yes |  |
| `azimuth_deg` | smallint | yes |  |
| `beamwidth_deg` | smallint | yes |  |
| `coverage_basis` | character varying(32) | yes |  |
| `coverage_radius_m` | integer | yes |  |
| `coverage_source_reference` | character varying(255) | yes |  |
| `coverage_verified_by` | character varying(64) | yes |  |
| `coverage_verified_at` | timestamp with time zone | yes |  |
| `source_type` | character varying(24) | no |  |
| `source_reference` | character varying(255) | yes |  |
| `batch_id` | uuid | yes |  |
| `source_row_number` | integer | yes |  |
| `source_file_id` | uuid | yes |  |
| `verification_status` | character varying(16) | no |  |
| `verified_by` | character varying(64) | yes |  |
| `verified_at` | timestamp with time zone | yes |  |
| `verification_note` | text | yes |  |
| `valid_from` | timestamp with time zone | no |  |
| `valid_to` | timestamp with time zone | yes |  |
| `validity` | tstzrange | yes |  |
| `change_type` | character varying(16) | no |  |
| `supersedes_version_id` | uuid | yes |  |
| `created_by` | character varying(64) | no |  |
| `created_at` | timestamp with time zone | no |  |
| `cell_attribution` | character varying(8) | no |  |
| `telecom_circle` | character varying(64) | yes |  |
| `pincode` | character(6) | yes |  |

Foreign keys:

- `FOREIGN KEY (batch_id, source_file_id) REFERENCES cdr.tower_import_batch(batch_id, file_id) MATCH FULL`
- `FOREIGN KEY (source_file_id) REFERENCES cdr.d3_file_object(file_id)`
- `FOREIGN KEY (supersedes_version_id, logical_key) REFERENCES cdr.cell_tower_version(tower_version_id, logical_key)`

</details>

<details>
<summary><code>cdr.cell_tower_verification_log</code> - table, 0 rows, 7 columns</summary>

Append-only log of every change of a cell tower version's verification status (old status, new status, note, who).

| Column | Type | Null | Key |
|---|---|---|---|
| `log_id` | bigint | no | PK |
| `tower_version_id` | uuid | no |  |
| `old_status` | character varying(16) | no |  |
| `new_status` | character varying(16) | no |  |
| `note` | text | yes |  |
| `actor` | character varying(64) | no |  |
| `recorded_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (tower_version_id) REFERENCES cdr.cell_tower_version(tower_version_id)`

</details>

<details>
<summary><code>cdr.tower_import_batch</code> - table, 4 rows, 20 columns</summary>

One tower master-data import (file, operator, identifier format, effective date, status) with counts of rows accepted, rejected, warned, new versions, closed versions and unchanged.

| Column | Type | Null | Key |
|---|---|---|---|
| `batch_id` | uuid | no | PK |
| `file_id` | uuid | no |  |
| `source_type` | character varying(24) | no |  |
| `source_reference` | character varying(255) | yes |  |
| `operator_code` | character varying(16) | yes |  |
| `identifier_format` | jsonb | no |  |
| `effective_from` | timestamp with time zone | no |  |
| `status` | character varying(24) | no |  |
| `duplicate_of_batch_id` | uuid | yes |  |
| `count_total` | integer | no |  |
| `count_accepted` | integer | no |  |
| `count_rejected` | integer | no |  |
| `count_warnings` | integer | no |  |
| `count_new_versions` | integer | no |  |
| `count_closed_versions` | integer | no |  |
| `count_unchanged` | integer | no |  |
| `failure_reason` | character varying(64) | yes |  |
| `requested_by` | character varying(64) | no |  |
| `created_at` | timestamp with time zone | no |  |
| `completed_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (duplicate_of_batch_id) REFERENCES cdr.tower_import_batch(batch_id)`
- `FOREIGN KEY (file_id) REFERENCES cdr.d3_file_object(file_id)`

</details>

<details>
<summary><code>cdr.tower_import_error</code> - table, 0 rows, 9 columns</summary>

A row-level problem found in a tower import (row number, field, error code, severity, message, raw row).

| Column | Type | Null | Key |
|---|---|---|---|
| `error_id` | bigint | no | PK |
| `batch_id` | uuid | no |  |
| `row_number` | integer | no |  |
| `field_name` | character varying(64) | no |  |
| `error_code` | character varying(48) | no |  |
| `severity` | character varying(8) | no |  |
| `message` | character varying(500) | no |  |
| `raw_row` | jsonb | yes |  |
| `recorded_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (batch_id) REFERENCES cdr.tower_import_batch(batch_id)`

</details>

<details>
<summary><code>cdr.location_finding</code> - table, 0 rows, 13 columns</summary>

A saved result of a location analysis (type, parameters, result, rule version) with its review status and reviewer.

| Column | Type | Null | Key |
|---|---|---|---|
| `finding_id` | uuid | no | PK |
| `case_id` | character varying(64) | no |  |
| `analysis_type` | character varying(32) | no |  |
| `title` | character varying(200) | no |  |
| `parameters` | jsonb | no |  |
| `result` | jsonb | no |  |
| `rule_version` | character varying(32) | no |  |
| `created_by` | character varying(64) | no |  |
| `created_at` | timestamp with time zone | no |  |
| `review_status` | character varying(16) | no |  |
| `reviewed_by` | character varying(64) | yes |  |
| `reviewed_at` | timestamp with time zone | yes |  |
| `review_note` | text | yes |  |

</details>

<details>
<summary><code>cdr.summary_final</code> - table, 0 rows, 11 columns</summary>

A finalised, signed-off summary of a location analysis: parameters, the snapshot, its SHA-256, rule version, who finalised it and when.

| Column | Type | Null | Key |
|---|---|---|---|
| `final_id` | uuid | no | PK |
| `case_id` | character varying(64) | no |  |
| `version` | integer | no |  |
| `period_from` | timestamp with time zone | no |  |
| `period_to` | timestamp with time zone | no |  |
| `parameters` | jsonb | no |  |
| `snapshot` | jsonb | no |  |
| `snapshot_sha256` | character(64) | no |  |
| `rule_version` | character varying(32) | no |  |
| `finalized_by` | character varying(64) | no |  |
| `finalized_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>cdr.d3_file_object</code> - table, 8 rows, 26 columns</summary>

Index of the encrypted files of the location module (reports, tower CSVs): purpose, status, case, name, sizes, SHA-256 of content and ciphertext, storage path, key version, scan result. The bytes are in the file store on disk, not in the database.

| Column | Type | Null | Key |
|---|---|---|---|
| `file_id` | uuid | no | PK |
| `purpose` | character varying(32) | no |  |
| `status` | character varying(24) | no |  |
| `case_id` | character varying(64) | yes |  |
| `original_file_name` | character varying(255) | yes |  |
| `declared_media_type` | character varying(100) | yes |  |
| `detected_media_type` | character varying(100) | yes |  |
| `size_bytes` | bigint | yes |  |
| `content_sha256` | character(64) | yes |  |
| `ciphertext_sha256` | character(64) | yes |  |
| `storage_path` | text | yes |  |
| `key_version` | character varying(64) | yes |  |
| `encryption_format` | character varying(16) | yes |  |
| `scan_status` | character varying(24) | yes |  |
| `scan_details` | jsonb | yes |  |
| `rejection_reason` | text | yes |  |
| `created_by` | character varying(64) | no |  |
| `created_at` | timestamp with time zone | no |  |
| `status_changed_at` | timestamp with time zone | no |  |
| `finalized_at` | timestamp with time zone | yes |  |
| `quarantine_reason` | character varying(64) | yes |  |
| `validation_report` | jsonb | yes |  |
| `review_status` | character varying(24) | yes |  |
| `reviewed_by` | character varying(64) | yes |  |
| `reviewed_at` | timestamp with time zone | yes |  |
| `review_note` | text | yes |  |

</details>

<details>
<summary><code>cdr.d3_event_outbox</code> - table, 373 rows, 22 columns</summary>

Outbox of location-module events waiting to be delivered to other systems (payload, hash, delivery status, attempts, lease). Guarantees events are delivered once and in order.

| Column | Type | Null | Key |
|---|---|---|---|
| `outbox_id` | bigint | no | PK |
| `event_id` | uuid | no |  |
| `event_kind` | character varying(8) | no |  |
| `aggregate_key` | character varying(128) | no |  |
| `sequence_no` | bigint | no |  |
| `payload` | jsonb | no |  |
| `payload_sha256` | character(64) | no |  |
| `status` | character varying(16) | no |  |
| `attempts` | integer | no |  |
| `next_attempt_at` | timestamp with time zone | no |  |
| `last_error` | text | yes |  |
| `receipt_id` | character varying(128) | yes |  |
| `occurred_at` | timestamp with time zone | no |  |
| `created_at` | timestamp with time zone | no |  |
| `delivered_at` | timestamp with time zone | yes |  |
| `reconciled_at` | timestamp with time zone | yes |  |
| `lease_owner` | character varying(128) | yes |  |
| `lease_token` | uuid | yes |  |
| `lease_expires_at` | timestamp with time zone | yes |  |
| `last_attempt_at` | timestamp with time zone | yes |  |
| `last_error_code` | character varying(32) | yes |  |
| `attempts_at_replay` | integer | no |  |

</details>

<details>
<summary><code>cdr.d3_outbox_delivery_log</code> - table, 0 rows, 12 columns</summary>

Append-only delivery history (no UPDATE/DELETE/TRUNCATE; trigger + grants)

| Column | Type | Null | Key |
|---|---|---|---|
| `log_id` | bigint | no | PK |
| `outbox_id` | bigint | no |  |
| `event_id` | uuid | no |  |
| `action` | character varying(24) | no |  |
| `outcome` | character varying(24) | no |  |
| `attempt_no` | integer | yes |  |
| `error_code` | character varying(32) | yes |  |
| `worker_id` | character varying(128) | yes |  |
| `actor` | character varying(64) | yes |  |
| `note` | character varying(500) | yes |  |
| `receipt_id` | character varying(128) | yes |  |
| `recorded_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (outbox_id) REFERENCES cdr.d3_event_outbox(outbox_id)`

</details>

<details>
<summary><code>cdr.alembic_version_import</code> - table, 1 rows, 1 columns</summary>

Alembic marker: which revision of the CDR import migration chain (`backend/cdr_alembic/import`) is applied.

| Column | Type | Null | Key |
|---|---|---|---|
| `version_num` | character varying(32) | no | PK |

</details>

<details>
<summary><code>cdr.alembic_version_location</code> - table, 1 rows, 1 columns</summary>

Alembic marker: which revision of the CDR location migration chain (`backend/cdr_alembic/location`) is applied.

| Column | Type | Null | Key |
|---|---|---|---|
| `version_num` | character varying(32) | no | PK |

</details>


### 6.3 Schema `ipdr`

<details>
<summary><code>ipdr.case_links</code> - table, 7 rows, 8 columns</summary>

The IPDR module's list of cases (case reference `KH-...`, title, status, who opened and closed it). Exports and data are tied to these.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `case_ref` | character varying(128) | no |  |
| `title` | character varying(300) | no |  |
| `status` | character varying(8) | no |  |
| `created_by` | bigint | no |  |
| `created_at` | timestamp with time zone | no |  |
| `closed_by` | bigint | yes |  |
| `closed_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (closed_by) REFERENCES ipdr.app_user(id)`
- `FOREIGN KEY (created_by) REFERENCES ipdr.app_user(id)`

</details>

<details>
<summary><code>ipdr.app_user</code> - table, 1 rows, 14 columns</summary>

IPDR user accounts (username, name, password hash, lock and failed-login counters, two-step verification state).

Personal or sensitive columns: `full_name`, `password_hash`, `password_changed_at`, `mfa_secret`, `mfa_pending_secret`, `mfa_enabled_at`, `mfa_last_step`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `username` | character varying(64) | no |  |
| `full_name` | character varying(200) | no |  |
| `password_hash` | text | no |  |
| `is_active` | boolean | no |  |
| `created_at` | timestamp with time zone | no |  |
| `last_login_at` | timestamp with time zone | yes |  |
| `failed_logins` | smallint | no |  |
| `locked_until` | timestamp with time zone | yes |  |
| `password_changed_at` | timestamp with time zone | no |  |
| `mfa_secret` | text | yes |  |
| `mfa_pending_secret` | text | yes |  |
| `mfa_enabled_at` | timestamp with time zone | yes |  |
| `mfa_last_step` | bigint | yes |  |

</details>

<details>
<summary><code>ipdr.app_role</code> - table, 7 rows, 3 columns</summary>

The IPDR role catalogue (role code and description).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | smallint | no | PK |
| `code` | character varying(32) | no |  |
| `description` | text | no |  |

</details>

<details>
<summary><code>ipdr.user_role</code> - table, 4 rows, 4 columns</summary>

Which IPDR role each IPDR user holds (who granted it and when).

| Column | Type | Null | Key |
|---|---|---|---|
| `user_id` | bigint | no | PK |
| `role_id` | smallint | no | PK |
| `granted_at` | timestamp with time zone | no |  |
| `granted_by` | bigint | yes |  |

Foreign keys:

- `FOREIGN KEY (granted_by) REFERENCES ipdr.app_user(id)`
- `FOREIGN KEY (role_id) REFERENCES ipdr.app_role(id) ON DELETE RESTRICT`
- `FOREIGN KEY (user_id) REFERENCES ipdr.app_user(id) ON DELETE CASCADE`

</details>

<details>
<summary><code>ipdr.mfa_recovery_code</code> - table, 0 rows, 6 columns</summary>

Hashed one-time recovery codes for IPDR two-step verification.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `user_id` | bigint | no |  |
| `code_hash` | text | no |  |
| `created_at` | timestamp with time zone | no |  |
| `used_at` | timestamp with time zone | yes |  |
| `revoked_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (user_id) REFERENCES ipdr.app_user(id)`

</details>

<details>
<summary><code>ipdr.unmask_grants</code> - table, 0 rows, 10 columns</summary>

Time-limited approvals to see unmasked personal data for one case (justification, requested, approved by, expires, revoked). Empty: nothing unmasked yet.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `user_id` | bigint | no |  |
| `case_id` | bigint | no |  |
| `justification` | text | no |  |
| `requested_at` | timestamp with time zone | no |  |
| `expires_at` | timestamp with time zone | no |  |
| `approved_by` | bigint | yes |  |
| `approved_at` | timestamp with time zone | yes |  |
| `revoked_by` | bigint | yes |  |
| `revoked_at` | timestamp with time zone | yes |  |

Foreign keys:

- `FOREIGN KEY (approved_by) REFERENCES ipdr.app_user(id)`
- `FOREIGN KEY (case_id) REFERENCES ipdr.case_links(id)`
- `FOREIGN KEY (revoked_by) REFERENCES ipdr.app_user(id)`
- `FOREIGN KEY (user_id) REFERENCES ipdr.app_user(id)`

</details>

<details>
<summary><code>ipdr.operators</code> - table, 1 rows, 11 columns</summary>

The telecom operators whose data is held (code, name, type, MCC, MNC, timezone, clock-skew tolerance, subscriber networks).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | smallint | no | PK |
| `code` | character varying(32) | no |  |
| `name` | character varying(200) | no |  |
| `operator_type` | character varying(16) | no |  |
| `mcc` | character varying(3) | yes |  |
| `mnc` | character varying(3) | yes |  |
| `timezone` | character varying(64) | no |  |
| `clock_skew_tolerance_ms` | integer | no |  |
| `active` | boolean | no |  |
| `created_at` | timestamp with time zone | no |  |
| `subscriber_networks` | cidr[] | no |  |

</details>

<details>
<summary><code>ipdr.ingest_batches</code> - table, 6 rows, 26 columns</summary>

Each file uploaded to IPDR: operator, kind of data, original name, size, SHA-256, legal reference, who received it, parser name and version, status, and counts of records received, parsed and rejected. The chain-of-custody starting point.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `source_kind` | character varying(16) | no |  |
| `data_kind` | character varying(16) | no |  |
| `original_filename` | character varying(512) | yes |  |
| `file_size_bytes` | bigint | yes |  |
| `sha256` | character varying(64) | no |  |
| `legal_ref` | character varying(200) | yes |  |
| `received_by` | character varying(200) | no |  |
| `received_at` | timestamp with time zone | no |  |
| `transport` | character varying(64) | no |  |
| `storage_path` | text | yes |  |
| `parser_name` | character varying(64) | yes |  |
| `parser_version` | character varying(32) | yes |  |
| `status` | character varying(16) | no |  |
| `records_received` | bigint | no |  |
| `records_parsed` | bigint | no |  |
| `records_rejected` | bigint | no |  |
| `error_detail` | text | yes |  |
| `started_at` | timestamp with time zone | yes |  |
| `completed_at` | timestamp with time zone | yes |  |
| `created_at` | timestamp with time zone | no |  |
| `attempt` | smallint | no |  |
| `deleted_at` | timestamp with time zone | yes |  |
| `deleted_by` | character varying(200) | yes |  |
| `delete_reason` | character varying(500) | yes |  |

Foreign keys:

- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`

</details>

<details>
<summary><code>ipdr.ingest_rejects</code> - table, 0 rows, 7 columns</summary>

Records of an upload that could not be parsed (reason code, detail, raw excerpt).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `reason_code` | character varying(64) | no |  |
| `reason_detail` | text | no |  |
| `raw_excerpt` | text | yes |  |
| `created_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (batch_id) REFERENCES ipdr.ingest_batches(id)`

</details>

<details>
<summary><code>ipdr.ipdr_flow</code> - partitioned table, 2,284 rows, 43 columns</summary>

PARTITIONED TABLE (one partition per day). The core IPDR data: one row per internet session or flow (subscriber IP and port, NAT public IP and port, destination IP, port and domain, protocol, bytes up and down, start, end, duration). See the partitions list below.

Personal or sensitive columns: `subscriber_ip`, `msisdn`, `imsi`, `imei`, `imeisv`.

| Column | Type | Null | Key |
|---|---|---|---|
| `event_id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `source_type` | character varying(8) | no |  |
| `session_start` | timestamp with time zone | no | PK |
| `session_end` | timestamp with time zone | no |  |
| `duration_ms` | bigint | yes |  |
| `subscriber_ip` | inet | no |  |
| `subscriber_port` | integer | yes |  |
| `nat_public_ip` | inet | yes |  |
| `nat_public_port` | integer | yes |  |
| `dst_ip` | inet | no |  |
| `dst_port` | integer | yes |  |
| `dst_domain` | character varying(253) | yes |  |
| `domain_source` | character varying(8) | yes |  |
| `protocol` | smallint | no |  |
| `app_protocol` | character varying(32) | yes |  |
| `bytes_up` | bigint | no |  |
| `bytes_down` | bigint | no |  |
| `packets_up` | bigint | no |  |
| `packets_down` | bigint | no |  |
| `sampling_rate` | integer | no |  |
| `msisdn` | character varying(16) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `imeisv` | character varying(16) | yes |  |
| `attribution` | character varying(8) | no |  |
| `attribution_ref` | uuid | yes |  |
| `session_type` | character varying(32) | yes |  |
| `apn` | character varying(100) | yes |  |
| `rat_type` | character varying(16) | yes |  |
| `cell_id` | character varying(32) | yes |  |
| `geo_dst_country` | character varying(2) | yes |  |
| `geo_dst_region` | character varying(100) | yes |  |
| `geo_dst_city` | character varying(100) | yes |  |
| `geo_dst_lat` | double precision | yes |  |
| `geo_dst_lon` | double precision | yes |  |
| `dst_asn` | bigint | yes |  |
| `dst_as_org` | character varying(200) | yes |  |
| `geoip_version_id` | integer | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (geoip_version_id) REFERENCES ipdr.geoip_version(id)`
- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`

</details>

<details>
<summary><code>ipdr.ipdr_flow_default</code> - table, 0 rows, 43 columns</summary>

Catch-all partition of `ipdr_flow` for rows outside the daily partitions.

Personal or sensitive columns: `subscriber_ip`, `msisdn`, `imsi`, `imei`, `imeisv`.

| Column | Type | Null | Key |
|---|---|---|---|
| `event_id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `source_type` | character varying(8) | no |  |
| `session_start` | timestamp with time zone | no | PK |
| `session_end` | timestamp with time zone | no |  |
| `duration_ms` | bigint | yes |  |
| `subscriber_ip` | inet | no |  |
| `subscriber_port` | integer | yes |  |
| `nat_public_ip` | inet | yes |  |
| `nat_public_port` | integer | yes |  |
| `dst_ip` | inet | no |  |
| `dst_port` | integer | yes |  |
| `dst_domain` | character varying(253) | yes |  |
| `domain_source` | character varying(8) | yes |  |
| `protocol` | smallint | no |  |
| `app_protocol` | character varying(32) | yes |  |
| `bytes_up` | bigint | no |  |
| `bytes_down` | bigint | no |  |
| `packets_up` | bigint | no |  |
| `packets_down` | bigint | no |  |
| `sampling_rate` | integer | no |  |
| `msisdn` | character varying(16) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `imeisv` | character varying(16) | yes |  |
| `attribution` | character varying(8) | no |  |
| `attribution_ref` | uuid | yes |  |
| `session_type` | character varying(32) | yes |  |
| `apn` | character varying(100) | yes |  |
| `rat_type` | character varying(16) | yes |  |
| `cell_id` | character varying(32) | yes |  |
| `geo_dst_country` | character varying(2) | yes |  |
| `geo_dst_region` | character varying(100) | yes |  |
| `geo_dst_city` | character varying(100) | yes |  |
| `geo_dst_lat` | double precision | yes |  |
| `geo_dst_lon` | double precision | yes |  |
| `dst_asn` | bigint | yes |  |
| `dst_as_org` | character varying(200) | yes |  |
| `geoip_version_id` | integer | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (geoip_version_id) REFERENCES ipdr.geoip_version(id)`
- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`

</details>

<details>
<summary><code>ipdr.flow_template</code> - table, 0 rows, 11 columns</summary>

NetFlow/IPFIX templates received from an exporter (needed to decode flow records). Empty when only file-based data is loaded.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `operator_id` | smallint | no |  |
| `protocol` | character varying(8) | no |  |
| `exporter_ip` | inet | no |  |
| `domain_id` | bigint | no |  |
| `template_id` | integer | no |  |
| `is_options` | boolean | no |  |
| `fields` | jsonb | no |  |
| `received_at` | timestamp with time zone | no |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`

</details>

<details>
<summary><code>ipdr.aaa_session</code> - table, 90 rows, 20 columns</summary>

RADIUS/AAA accounting sessions from the operator: which subscriber (MSISDN, IMSI, IMEI) had which framed IP between start and stop, on which cell and radio type. Used to map an IP address to a person.

Personal or sensitive columns: `framed_ip`, `msisdn`, `imsi`, `imei`, `imeisv`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `realm` | character varying(100) | yes |  |
| `framed_ip` | inet | no |  |
| `msisdn` | character varying(16) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `imeisv` | character varying(16) | yes |  |
| `session_id` | character varying(128) | no |  |
| `nas_ip` | inet | yes |  |
| `acct_start` | timestamp with time zone | no |  |
| `acct_stop` | timestamp with time zone | yes |  |
| `last_interim` | timestamp with time zone | yes |  |
| `rat_type` | character varying(16) | yes |  |
| `cell_id` | character varying(64) | yes |  |
| `session_period` | tstzrange | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.aaa_session(id)`

</details>

<details>
<summary><code>ipdr.nat_translation</code> - table, 90 rows, 19 columns</summary>

Carrier-grade NAT logs: which private IP and port range was mapped to which public IP and port range, for how long. Used to resolve a public IP and port back to a subscriber.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `nat_device` | character varying(100) | no |  |
| `realm` | character varying(100) | yes |  |
| `private_ip` | inet | no |  |
| `private_port` | integer | yes |  |
| `public_ip` | inet | no |  |
| `port_start` | integer | no |  |
| `port_end` | integer | no |  |
| `protocol` | smallint | yes |  |
| `alloc_start` | timestamp with time zone | no |  |
| `alloc_end` | timestamp with time zone | yes |  |
| `event_kind` | character varying(8) | no |  |
| `port_range` | int4range | yes |  |
| `alloc_period` | tstzrange | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.nat_translation(id)`

</details>

<details>
<summary><code>ipdr.subscriber_profile</code> - table, 4 rows, 20 columns</summary>

Subscriber details supplied by the operator (MSISDN, IMSI, IMEI, name, address, e-mail, ID document, connection type, activation date, device model). Personal data: masked in exports unless an unmask grant exists.

Personal or sensitive columns: `msisdn`, `imsi`, `imei`, `full_name`, `address`, `pincode`, `email`, `alt_msisdn`, `id_document`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `msisdn` | character varying(16) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `full_name` | character varying(200) | no |  |
| `address` | character varying(500) | yes |  |
| `city` | character varying(100) | yes |  |
| `state` | character varying(100) | yes |  |
| `pincode` | character varying(10) | yes |  |
| `email` | character varying(254) | yes |  |
| `alt_msisdn` | character varying(16) | yes |  |
| `id_document` | character varying(120) | yes |  |
| `connection_type` | character varying(16) | yes |  |
| `activation_date` | date | yes |  |
| `device_model` | character varying(100) | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.subscriber_profile(id)`

</details>

<details>
<summary><code>ipdr.device_artefact</code> - table, 28 rows, 16 columns</summary>

Device-related evidence tied to a subscriber and time (artefact type, URL, host, title, source, note).

Personal or sensitive columns: `msisdn`, `imsi`, `imei`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `msisdn` | character varying(16) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `observed_at` | timestamp with time zone | no |  |
| `artefact_type` | character varying(32) | no |  |
| `url` | character varying(2000) | yes |  |
| `host` | character varying(253) | yes |  |
| `title` | character varying(300) | yes |  |
| `source` | character varying(200) | no |  |
| `note` | character varying(500) | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.device_artefact(id)`

</details>

<details>
<summary><code>ipdr.cdr_record</code> - table, 102 rows, 16 columns</summary>

Call detail records supplied by an operator alongside IPDR data (record type, direction, A and B numbers, IMSI, IMEI, time, duration, cell, LAC).

Personal or sensitive columns: `a_msisdn`, `b_number`, `imsi`, `imei`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `record_type` | character varying(8) | no |  |
| `direction` | character varying(4) | yes |  |
| `a_msisdn` | character varying(16) | no |  |
| `b_number` | character varying(21) | yes |  |
| `imsi` | character varying(15) | yes |  |
| `imei` | character varying(16) | yes |  |
| `start_time` | timestamp with time zone | no |  |
| `duration_s` | integer | no |  |
| `cell_id` | character varying(32) | yes |  |
| `lac` | character varying(16) | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.cdr_record(id)`

</details>

<details>
<summary><code>ipdr.cell_site</code> - table, 114 rows, 17 columns</summary>

Cell site master data supplied by the operator (cell id, site name, coordinates, azimuth, coverage, city, state, address, radio type).

Personal or sensitive columns: `address`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `operator_id` | smallint | no |  |
| `cell_id` | character varying(32) | no |  |
| `site_id` | character varying(64) | yes |  |
| `site_name` | character varying(200) | no |  |
| `latitude` | double precision | no |  |
| `longitude` | double precision | no |  |
| `azimuth` | smallint | yes |  |
| `coverage_m` | integer | yes |  |
| `city` | character varying(100) | yes |  |
| `state` | character varying(100) | yes |  |
| `address` | character varying(300) | yes |  |
| `rat` | character varying(16) | yes |  |
| `ingest_batch_id` | uuid | no |  |
| `source_record_ref` | character varying(200) | no |  |
| `supersedes` | uuid | yes |  |
| `ingest_time` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (ingest_batch_id) REFERENCES ipdr.ingest_batches(id)`
- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (supersedes) REFERENCES ipdr.cell_site(id)`

</details>

<details>
<summary><code>ipdr.ti_feed_snapshot</code> - table, 5 rows, 9 columns</summary>

Each loaded threat-intelligence feed version (feed, label, source URL, SHA-256, indicator count, who loaded it).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | integer | no | PK |
| `feed` | character varying(64) | no |  |
| `version_label` | character varying(64) | no |  |
| `source_url` | text | yes |  |
| `sha256` | character varying(64) | no |  |
| `retrieved_at` | timestamp with time zone | no |  |
| `indicator_count` | bigint | no |  |
| `loaded_at` | timestamp with time zone | no |  |
| `loaded_by` | character varying(64) | yes |  |

</details>

<details>
<summary><code>ipdr.ti_indicator</code> - table, 50 rows, 14 columns</summary>

Threat-intelligence indicators (IP network, domain or URL, category, confidence, score, validity).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `snapshot_id` | integer | no |  |
| `indicator_type` | character varying(8) | no |  |
| `ip_network` | cidr | yes |  |
| `domain` | character varying(253) | yes |  |
| `url` | text | yes |  |
| `category` | character varying(16) | no |  |
| `confidence` | smallint | no |  |
| `score` | smallint | no |  |
| `first_seen` | timestamp with time zone | yes |  |
| `valid_from` | timestamp with time zone | no |  |
| `valid_to` | timestamp with time zone | yes |  |
| `description` | text | yes |  |
| `match_subdomains` | boolean | no |  |

Foreign keys:

- `FOREIGN KEY (snapshot_id) REFERENCES ipdr.ti_feed_snapshot(id)`

</details>

<details>
<summary><code>ipdr.ti_match</code> - table, 1,520 rows, 8 columns</summary>

Hits between flows and threat-intelligence indicators (which flow, which indicator, matched on what).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `event_id` | uuid | no |  |
| `session_start` | timestamp with time zone | no |  |
| `indicator_id` | bigint | no |  |
| `category` | character varying(16) | no |  |
| `matched_on` | character varying(16) | no |  |
| `match_mode` | character varying(8) | no |  |
| `matched_at` | timestamp with time zone | no |  |

Foreign keys:

- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261027(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261028(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261029(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261030(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261031(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261101(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261102(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261103(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261104(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261105(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261106(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261107(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261108(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261109(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_p20261122(event_id, session_start)`
- `FOREIGN KEY (event_id, session_start) REFERENCES ipdr.ipdr_flow_default(event_id, session_start)`
- `FOREIGN KEY (indicator_id) REFERENCES ipdr.ti_indicator(id)`

</details>

<details>
<summary><code>ipdr.geoip_version</code> - table, 2 rows, 7 columns</summary>

Each loaded GeoIP database version (source, label, SHA-256, record count, which one is active).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | integer | no | PK |
| `source` | character varying(64) | no |  |
| `version_label` | character varying(64) | no |  |
| `sha256` | character varying(64) | no |  |
| `record_count` | bigint | no |  |
| `is_active` | boolean | no |  |
| `loaded_at` | timestamp with time zone | no |  |

</details>

<details>
<summary><code>ipdr.geoip_range</code> - table, 76 rows, 10 columns</summary>

IP ranges of the loaded GeoIP database (network, country, region, city, coordinates, ASN and organisation).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `version_id` | integer | no |  |
| `network` | cidr | no |  |
| `country_code` | character varying(2) | yes |  |
| `region` | character varying(100) | yes |  |
| `city` | character varying(100) | yes |  |
| `latitude` | double precision | yes |  |
| `longitude` | double precision | yes |  |
| `asn` | bigint | yes |  |
| `as_org` | character varying(200) | yes |  |

Foreign keys:

- `FOREIGN KEY (version_id) REFERENCES ipdr.geoip_version(id)`

</details>

<details>
<summary><code>ipdr.anomaly_run</code> - table, 12 rows, 11 columns</summary>

One run of the anomaly detectors (model version, time range, detectors, parameters, how many anomalies found and inserted).

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `model_version` | character varying(32) | no |  |
| `time_from` | timestamp with time zone | no |  |
| `time_to` | timestamp with time zone | no |  |
| `detectors` | character varying(32)[] | no |  |
| `parameters` | jsonb | no |  |
| `started_by` | character varying(64) | no |  |
| `started_at` | timestamp with time zone | no |  |
| `finished_at` | timestamp with time zone | no |  |
| `detections` | integer | no |  |
| `inserted` | integer | no |  |

</details>

<details>
<summary><code>ipdr.anomaly</code> - table, 10 rows, 22 columns</summary>

A detected anomaly (detector, subject, time window, observed value against the baseline, robust z-score, explanation) with its triage status and who triaged it.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | bigint | no | PK |
| `detector` | character varying(32) | no |  |
| `model_version` | character varying(32) | no |  |
| `subject_type` | character varying(16) | no |  |
| `subject_value` | character varying(64) | no |  |
| `operator_id` | smallint | yes |  |
| `window_start` | timestamp with time zone | no |  |
| `window_end` | timestamp with time zone | no |  |
| `feature` | character varying(64) | no |  |
| `baseline_median` | double precision | yes |  |
| `baseline_mad` | double precision | yes |  |
| `observed` | double precision | no |  |
| `robust_z` | double precision | yes |  |
| `score` | double precision | no |  |
| `explanation` | text | no |  |
| `status` | character varying(16) | no |  |
| `detected_at` | timestamp with time zone | no |  |
| `run_id` | bigint | yes |  |
| `details` | jsonb | no |  |
| `triaged_by` | bigint | yes |  |
| `triaged_at` | timestamp with time zone | yes |  |
| `triage_note` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (operator_id) REFERENCES ipdr.operators(id)`
- `FOREIGN KEY (run_id) REFERENCES ipdr.anomaly_run(id)`
- `FOREIGN KEY (triaged_by) REFERENCES ipdr.app_user(id)`

</details>

<details>
<summary><code>ipdr.exports</code> - table, 10 rows, 22 columns</summary>

Signed export packages produced for a case: who made it, format, the query and its SHA-256, row count, masked or unmasked, justification, recipient, file list with hashes, manifest hash, Ed25519 signature, key fingerprint, and deletion tombstone.

Personal or sensitive columns: `signature`.

| Column | Type | Null | Key |
|---|---|---|---|
| `id` | uuid | no | PK |
| `case_id` | bigint | no |  |
| `created_by` | bigint | no |  |
| `created_at` | timestamp with time zone | no |  |
| `source_type` | character varying(32) | no |  |
| `format` | character varying(8) | no |  |
| `query` | jsonb | no |  |
| `query_sha256` | character varying(64) | no |  |
| `row_count` | bigint | no |  |
| `masked` | boolean | no |  |
| `grant_id` | uuid | yes |  |
| `justification` | text | no |  |
| `recipient` | character varying(200) | yes |  |
| `storage_path` | text | no |  |
| `files` | jsonb | no |  |
| `manifest_sha256` | character varying(64) | no |  |
| `signature` | text | no |  |
| `key_fingerprint` | character varying(64) | no |  |
| `unmask_basis` | character varying(32) | yes |  |
| `deleted_at` | timestamp with time zone | yes |  |
| `deleted_by` | character varying(64) | yes |  |
| `delete_reason` | text | yes |  |

Foreign keys:

- `FOREIGN KEY (case_id) REFERENCES ipdr.case_links(id)`
- `FOREIGN KEY (created_by) REFERENCES ipdr.app_user(id)`
- `FOREIGN KEY (grant_id) REFERENCES ipdr.unmask_grants(id)`

</details>

<details>
<summary><code>ipdr.audit_ledger</code> - table, 348 rows, 14 columns</summary>

Hash-chained audit ledger of everything done in IPDR (who, action, target, case, justification, client IP, outcome, previous hash and own hash). Append-only.

| Column | Type | Null | Key |
|---|---|---|---|
| `seq` | bigint | no | PK |
| `occurred_at` | timestamp with time zone | no |  |
| `actor_user_id` | bigint | yes |  |
| `actor_username` | character varying(64) | no |  |
| `action` | character varying(64) | no |  |
| `target_type` | character varying(64) | yes |  |
| `target_ref` | character varying(256) | yes |  |
| `case_ref` | character varying(128) | yes |  |
| `justification` | text | yes |  |
| `client_ip` | inet | yes |  |
| `outcome` | character varying(16) | no |  |
| `details` | jsonb | no |  |
| `prev_hash` | character varying(64) | no |  |
| `hash` | character varying(64) | no |  |

Foreign keys:

- `FOREIGN KEY (actor_user_id) REFERENCES ipdr.app_user(id)`

</details>

<details>
<summary><code>ipdr.alembic_version</code> - table, 1 rows, 1 columns</summary>

Alembic marker: which revision of the IPDR migration chain (`backend/ipdr_alembic`) is applied.

| Column | Type | Null | Key |
|---|---|---|---|
| `version_num` | character varying(32) | no | PK |

</details>


## 7. Keeping this section correct

Tables, columns and counts above come from the live database. After a migration, regenerate them by reading `information_schema` and `pg_class` for the schemas `public`, `cdr` and `ipdr`, or ask for a refresh. Counts here are not authoritative; the database is.
