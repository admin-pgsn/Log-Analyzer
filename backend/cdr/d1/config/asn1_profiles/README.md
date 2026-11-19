# ASN.1 decoding profiles

Put team-approved decoding profiles here: one `<name>.json` per profile, plus the ASN.1
module files it lists (same folder). The backend reads this folder from `ASN1_PROFILE_DIR`.
Two profiles for the public 3GPP TS 32.298 standard are bundled (see the end of this file). **No operator-specific profile is shipped**: the operator's ASN.1 modules and version must come from the
team or the operator (docs/10 #45).

```json
{
  "description": "Operator X PS CDRs (as delivered)",
  "specification": "e.g. 3GPP TS 32.298 V16.x.0 GPRS charging data types",
  "modules": ["Module1.asn", "Module2.asn"],
  "record_type": "CallEventRecord",
  "codec": "ber",
  "framing": "stream",
  "records_path": [],
  "header_bytes": 0,
  "padding_bytes": [],
  "value_decoders": {"servedIMSI": "tbcd", "servedMSISDN": "isdn_address_string",
                     "recordOpeningTime": "bcd_timestamp_3gpp"},
  "timestamp_century": 2000
}
```

| Key | Meaning |
|---|---|
| `codec` | `ber`, `der`, `per`, `uper`, `oer`, `xer`, `jer` (asn1tools) |
| `framing` | `stream`: records back to back (ber/der/per/uper/oer). `single`: the file is one value; `records_path` leads to the SEQUENCE OF records |
| `header_bytes`, `padding_bytes` | Vendor file header to skip, and filler bytes between records, **only as documented by the vendor** |
| `value_decoders` | Field path (glob allowed) → `tbcd`, `isdn_address_string` (3GPP TS 29.002), `bcd_timestamp_3gpp` (3GPP TS 32.298 TimeStamp; needs `timestamp_century`), `utf8`, `ascii`, `hex` |

Decoded records become columns named after the schema's identifiers (`a.b`, CHOICE
alternatives as `field.alternative`, SEQUENCE OF items as `field.0`). Map them to the
contract fields in the field-mapping step. The profile and module SHA-256 hashes are
recorded per file in `source_files.parse_options.format_provenance`.


## Bundled profile: official 3GPP TS 32.298 CS CDRs (`3gpp-ts32298-ha0-cs.json`)
- **Schema:** official 3GPP TS 32.298 V17.10.0 `CSChargingDataTypes`, archive `32.298-ha0 ASN1.zip` (2024-05-14), from
  https://www.3gpp.org/ftp/Specs/archive/32_series/32.298/ASN.1/ ; SHA-256 `846af9bd3bda0d8bbd23d0592b9774a3dabfa316ac900fb04c2614f25473936f`.
  Fetch with `python backend/scripts/dev/fetch_3gpp_asn1.py`; the modules go to `3gpp/` (git-ignored).
- **Record type:** `CSRecord` (BER) in a TS 32.297 CDR file (`framing: ts32297`).
- **`schema_compat: class_field_open_types`:** asn1tools cannot parse information-object-class field references. Only the X.721 `DMI-EXTENSION`, TS 29.002 `MAP-EXTENSION` and X.711 `CMIP-AVA` references are rewritten to OBJECT IDENTIFIER and ANY; all 15 Rel-17 charging modules then compile.
- **Derived columns follow TS 32.298 semantics:**
  - MO record: `servedMSISDN` = A-party, `calledNumber` = B-party.
  - MT record: `callingNumber` = A-party, `servedMSISDN` = B-party.
  - Also `answer_time`, `call_duration`, `served_imsi`/`served_imei`, `lac`, `cell_id` (binary → decimal) and `record_kind` ("MO call" / "MT call").
- **TS 32.297 framing:** the file header length is octets 5–8 and the CDR count octets 19–22. Each CDR header is 4 octets, or 5 when Release Identifier = 7, with a 2-octet CDR length excluding the header. The data record format must match the codec (BER = 1).
  - The first-listed field of octets 3 and 4 is read from the high bits. This follows the field order in the specification table; it is **not yet confirmed on a real operator file**.
- **Verified end to end:** `tests/integration/test_asn1_3gpp_official.py` (decode → preview → map → validate → PostgreSQL, rolled back). It uses records encoded from the official schema with synthetic values.
- **Operator-specific limitations:**
  - Vendors add proprietary extensions and may deliver other releases.
  - Some files lack TS 32.297 headers, or use padding or blocking. Use `framing: stream`, `header_bytes` and `padding_bytes` per operator.
  - This profile maps CS MO/MT call records and MO/MT SMS records (`record_kind` "MO SMS" / "MT SMS"; `event_time` holds the call seizure time or the SMS origination/delivery time). For an MO SMS, `a_number` is the served MSISDN and `b_number` the destination number. An MT SMS record carries only the SMS centre address, so `a_number` stays empty and the centre is in `service_centre`; the sender is never guessed.
  - IMS and CHF records need their own profile (their modules compile).

## Bundled profile: official 3GPP TS 32.298 packet-data CDRs (`3gpp-ts32298-ha0-ps.json`)
- **Schema:** the official `GPRSChargingDataTypes` module from the same archive (fetched by the same script), record type `GPRSRecord`, BER, TS 32.297 framing.
- **Mapped records:** SGSN PDP (`record_kind` "Data (SGSN)"), S-GW ("Data (S-GW)") and P-GW ("Data (P-GW)"). Derived columns: `a_number` (served MSISDN), `served_imsi`, `served_imei`, `start_time` (record opening time), `duration`, `apn`, and, for SGSN records only, `lac` and `cell_id`. The S-GW and P-GW user location is an encoded octet string and is not interpreted; it is kept as a raw column.
- **Not covered:** the other GPRSRecord alternatives (SGSN MM/SMS/LCS/MBMS, GGSN MBMS, TDF, IPE, ePDG, TWAG), the traffic-volume lists and the served IP address. Their raw columns are still decoded.
- **Tests:** `tests/unit/test_asn1_3gpp_sms.py` and `tests/unit/test_asn1_3gpp_ps.py` (records encoded from the official schema with synthetic values; not verified against an operator file).

## Operator-specific profiles: what is needed

The profile mechanism already supports operator-specific files: modules (any ASN.1 file set asn1tools can compile), record type, codec (BER/DER/PER/UPER/OER/XER/JER), framing (`stream`, `single`, `ts32297`), `header_bytes`, `padding_bytes`, `value_decoders`, `derived_columns` and `choice_labels`. Adding an operator is a new `<name>.json` plus its module files in this folder; no code change is needed unless the operator's file uses a container or schema construct the framings and the `schema_compat` list do not cover (currently only `class_field_open_types`). No operator profile is shipped because none can be written without operator material. Per operator, please supply:

1. The ASN.1 module files and their version/release (and the operator's extensions, if any).
2. One or more sample files with the expected decoded values (a few records written out by the operator or its vendor), ideally with a corrupt-record example.
3. The container layout: file header length, blocking/padding, record length prefixes, and the codec.
4. Field semantics: which field is the calling and the called party for each record type, which time field and time zone, the units of duration, and how cell/LAC are encoded.
5. Whether the operator delivers files compressed or archived (not handled by the parser; extraction would be an intake step).
